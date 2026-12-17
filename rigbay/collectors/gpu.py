"""Cross-platform GPU collector: NVML ctypes (Linux/Windows), AMD sysfs (Linux), winreg (Windows), IOAccelerator (macOS)."""

from __future__ import annotations

import ctypes
from dataclasses import dataclass, field
import glob
import os
from pathlib import Path
import re
import shutil
import subprocess
import sys
import threading
import time

from ..platform_os import NO_WINDOW_FLAGS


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


_WB_L = r"(?<![A-Za-z0-9_-])"
_WB_R = r"(?:\.exe)?(?![A-Za-z0-9_-])"

LLM_PATTERNS = re.compile(
    _WB_L
    + r"(llama[-_]?server|llama[-_]?swap|llama\.cpp|vllm|ollama|kobold(?:cpp)?|exllama\d*|"
    + r"sglang|text-generation(?:-launcher)?|comfyui|tabbyapi|trellis|lmstudio|aphrodite|tgi)"
    + _WB_R,
    re.IGNORECASE,
)

DCC_PATTERNS = re.compile(
    _WB_L
    + r"(?:nuke\d*(?:\.\d+)?|nukex|nukestudio|houdini(?:fx|core)?|hindie|hython|hbatch|"
    + r"karma|mantra|husk|pdg|unrealeditor|shadercompilewo(?:rker)?|unreallightmass|"
    + r"blender|maya\.bin|mayabatch|maya|kick|resolve|substance(?:[_\s-]?3d)?|"
    + r"mari(?:\d+(?:\.\d+)*)?|katana|natron|zbrush|cinema4d|octane|redshift)"
    + _WB_R,
    re.IGNORECASE,
)

GAME_PATTERNS = re.compile(
    _WB_L
    + r"(?:gamescope|proton|wine64(?:-preloader)?|wineserver|lutris|heroic|retroarch|"
    + r"mangohud|cyberpunk\d*|eldenring|baldurs\w*|hl2_linux|cs2|dota2|factorio|"
    + r"minecraft|starfield|witcher\d*|valheim|helldivers\d*)"
    + _WB_R
    + r"|steamapps[/\\]common[/\\]",
    re.IGNORECASE,
)

_IDLE_GAME_CLIENTS = frozenset({
    "steam",
    "steamwebhelper",
    "steamservice",
    "steamerrorreporter",
    "steam-runtime-launcher-service",
})


def classify_process_tag(comm: str, cmdline: str = "") -> str:
    """Classify a process as 'LLM', 'DCC', 'GAME', or '' without false substring matches or idle Steam."""
    clean_comm = (comm or "").strip().lower()
    if clean_comm.endswith(".exe"):
        clean_comm = clean_comm[:-4]
    hay = f"{comm} {cmdline}".strip()
    if not hay:
        return ""
    if LLM_PATTERNS.search(hay):
        return "LLM"
    if DCC_PATTERNS.search(hay):
        return "DCC"
    if clean_comm in _IDLE_GAME_CLIENTS:
        return ""
    if GAME_PATTERNS.search(hay):
        return "GAME"
    return ""


def shorten_gpu_name(name: str) -> str:
    s = name.strip()
    s = re.sub(r"^NVIDIA\s+", "", s, flags=re.IGNORECASE)
    s = re.sub(r"^GeForce\s+", "", s, flags=re.IGNORECASE)
    s = re.sub(r"\s+Max-Q\s+Workstation\s+Edition$", " Max-Q", s, flags=re.IGNORECASE)
    s = re.sub(r"\s+Workstation\s+Edition$", "", s, flags=re.IGNORECASE)
    s = re.sub(r"\s+Laptop\s+GPU$", " Mobile", s, flags=re.IGNORECASE)
    return s


_PROC_CLASS_CACHE: dict[int, tuple[str, str, float]] = {}


def _classify_process(pid: int) -> tuple[str, str]:
    """Read process name and cmdline cleanly across Linux (/proc), Windows, and macOS (psutil), cached 5s per PID."""
    now = time.monotonic()
    hit = _PROC_CLASS_CACHE.get(pid)
    if hit is not None and hit[2] > now:
        return hit[0], hit[1]
    if len(_PROC_CLASS_CACHE) > 128:
        expired = [k for k, v in _PROC_CLASS_CACHE.items() if v[2] <= now]
        for k in expired:
            del _PROC_CLASS_CACHE[k]
    comm = ""
    cmdline = ""
    if sys.platform.startswith("linux"):
        try:
            comm = Path(f"/proc/{pid}/comm").read_text(encoding="utf-8", errors="ignore").strip()
        except OSError:
            pass
        try:
            raw = Path(f"/proc/{pid}/cmdline").read_bytes()
            cmdline = raw.replace(b"\x00", b" ").decode("utf-8", errors="ignore").strip()
        except OSError:
            pass
    else:
        try:
            import psutil

            p = psutil.Process(pid)
            comm = (p.name() or "").strip()
            try:
                cmdline = " ".join(p.cmdline() or []).strip()
            except Exception:
                cmdline = comm
        except Exception:
            pass

    tag = classify_process_tag(comm, cmdline)

    label = comm or f"pid:{pid}"
    low_lbl = label.lower()
    if low_lbl.endswith(".exe"):
        low_lbl = low_lbl[:-4]
        label = label[:-4]
    # Expand Linux 15-char truncated /proc/comm names (e.g. VLLM::EngineCor -> vLLM Engine)
    if low_lbl.startswith("vllm"):
        label = "vLLM Engine"
        tag = "LLM"
    elif "unrealeditor" in low_lbl:
        label = "Unreal Editor"
        tag = "DCC"
    elif "shadercompilewo" in low_lbl:
        label = "ShaderCompiler"
        tag = "DCC"
    elif low_lbl.startswith("houdinifx"):
        label = "Houdini FX"
        tag = "DCC"
    elif low_lbl.startswith("houdinicore") or low_lbl == "houdini":
        label = "Houdini"
        tag = "DCC"
    elif low_lbl.startswith("hindie"):
        label = "Houdini Indie"
        tag = "DCC"
    elif low_lbl.startswith("hython"):
        label = "Hython"
        tag = "DCC"
    elif low_lbl.startswith("karma"):
        label = "Karma XPU"
        tag = "DCC"
    elif low_lbl.startswith("husk"):
        label = "Husk USD"
        tag = "DCC"
    elif low_lbl.startswith("nuke"):
        label = "Nuke"
        tag = "DCC"
    elif low_lbl == "resolve":
        label = "DaVinci Resolve"
        tag = "DCC"
    elif low_lbl.startswith("blender"):
        label = "Blender"
        tag = "DCC"
    elif low_lbl.startswith("maya"):
        label = "Maya"
        tag = "DCC"
    elif label.startswith("python") and cmdline:
        m = LLM_PATTERNS.search(cmdline)
        if m:
            label = m.group(1)
        else:
            parts = cmdline.split()
            for tok in parts[1:4]:
                if not tok.startswith("-"):
                    label = os.path.basename(tok)[:24]
                    break
    _PROC_CLASS_CACHE[pid] = (label, tag, now + 5.0)
    return label, tag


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


def parse_macos_ioreg_gpu(text: str, start_index: int = 0) -> list[GpuMetrics]:
    """Parse `ioreg -r -d 1 -w 0 -c IOAccelerator` output for Apple Silicon / Metal GPUs."""
    out: list[GpuMetrics] = []
    idx = start_index
    blocks = re.split(r"(?=^\+-o\s+)", text, flags=re.MULTILINE)
    for blk in blocks:
        if "PerformanceStatistics" not in blk and "model" not in blk:
            continue
        m_model = re.search(r'"model"\s*=\s*"([^"]+)"', blk)
        if not m_model:
            m_model = re.search(r'"IOClass"\s*=\s*"([^"]+)"', blk)
        if not m_model:
            continue
        name = m_model.group(1).strip()
        if not name:
            continue
        util_gpu = 0.0
        m_util = re.search(r'"Device Utilization %"\s*=\s*(\d+)', blk)
        if m_util:
            util_gpu = float(m_util.group(1))
        vram_used_mib = 0.0
        m_used = re.search(r'"In use system memory"\s*=\s*(\d+)', blk)
        if not m_used:
            m_used = re.search(r'"vramUsedBytes"\s*=\s*(\d+)', blk)
        if m_used:
            vram_used_mib = int(m_used.group(1)) / (1024.0 * 1024.0)
        vram_tot_mib = 0.0
        m_tot = re.search(r'"Alloc system memory"\s*=\s*(\d+)', blk)
        if not m_tot:
            m_tot = re.search(r'"VRAM,totalMB"\s*=\s*(\d+)', blk)
            if m_tot:
                vram_tot_mib = float(m_tot.group(1))
        else:
            vram_tot_mib = int(m_tot.group(1)) / (1024.0 * 1024.0)
        if vram_tot_mib < vram_used_mib:
            vram_tot_mib = max(vram_used_mib, 1024.0)
        short = shorten_gpu_name(re.sub(r"^Apple\s+", "Apple ", name))[:24]
        out.append(
            GpuMetrics(
                index=idx,
                name=name,
                short_name=short,
                util_gpu_pct=min(100.0, max(0.0, util_gpu)),
                vram_used_mib=vram_used_mib,
                vram_total_mib=vram_tot_mib,
                vram_free_mib=max(0.0, vram_tot_mib - vram_used_mib),
            )
        )
        idx += 1
    return out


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
        # Cached NVML function pointers & slow-changing hardware values (fan 3s, power limit 10s)
        self._fn_pwr_lim = None
        self._fn_comp_procs: tuple | None = None
        self._fn_gfx_procs: tuple | None = None
        self._fan_cache: dict[int, tuple[int | None, float]] = {}
        self._plim_cache: dict[int, tuple[float | None, float]] = {}
        # Cached Linux AMD sysfs card list (re-discovered every 60s -> 0 syscalls on NVIDIA-only rigs)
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
        self._bg_thread = threading.Thread(
            target=self._bg_loop, args=(mode,), name=f"rigbay-gpu-{mode}", daemon=True
        )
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
            except Exception:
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

    def _init_nvml(self) -> None:
        if sys.platform == "darwin":
            return
        if sys.platform == "win32":
            sysroot = os.environ.get("SystemRoot", r"C:\Windows")
            progfiles = os.environ.get("ProgramFiles", r"C:\Program Files")
            candidates: list[str] = [
                "nvml.dll",
                os.path.join(sysroot, "System32", "nvml.dll"),
                os.path.join(progfiles, "NVIDIA Corporation", "NVSMI", "nvml.dll"),
            ]
            loader = getattr(ctypes, "WinDLL", ctypes.CDLL)
        else:
            candidates = ["libnvidia-ml.so.1", "libnvidia-ml.so"]
            loader = ctypes.CDLL

        for libname in candidates:
            try:
                lib = loader(libname)
            except OSError:
                continue
            try:
                init_fn = getattr(lib, "nvmlInit_v2", None) or getattr(lib, "nvmlInit")
                if init_fn() != self.NVML_SUCCESS:
                    continue
                count = ctypes.c_uint(0)
                get_count = getattr(lib, "nvmlDeviceGetCount_v2", None) or getattr(
                    lib, "nvmlDeviceGetCount"
                )
                if get_count(ctypes.byref(count)) != self.NVML_SUCCESS:
                    continue
                get_handle = getattr(lib, "nvmlDeviceGetHandleByIndex_v2", None) or getattr(
                    lib, "nvmlDeviceGetHandleByIndex"
                )
                handles = []
                for idx in range(count.value):
                    h = ctypes.c_void_p()
                    if get_handle(idx, ctypes.byref(h)) == self.NVML_SUCCESS:
                        buf = ctypes.create_string_buffer(128)
                        lib.nvmlDeviceGetName(h, buf, 128)
                        full_name = buf.value.decode("utf-8", errors="replace").strip()
                        handles.append((idx, h, full_name, shorten_gpu_name(full_name)))
                self._nvml = lib
                self._handles = handles
                self._fn_pwr_lim = getattr(lib, "nvmlDeviceGetEnforcedPowerLimit", None) or getattr(
                    lib, "nvmlDeviceGetPowerManagementLimit", None
                )
                for fn_name, cls in (
                    ("nvmlDeviceGetComputeRunningProcesses_v3", _NvmlProcessInfoV2),
                    ("nvmlDeviceGetComputeRunningProcesses_v2", _NvmlProcessInfoV2),
                    ("nvmlDeviceGetComputeRunningProcesses", _NvmlProcessInfoV1),
                ):
                    f = getattr(lib, fn_name, None)
                    if f is not None:
                        self._fn_comp_procs = (f, cls)
                        break
                for fn_name, cls in (
                    ("nvmlDeviceGetGraphicsRunningProcesses_v3", _NvmlProcessInfoV2),
                    ("nvmlDeviceGetGraphicsRunningProcesses_v2", _NvmlProcessInfoV2),
                    ("nvmlDeviceGetGraphicsRunningProcesses", _NvmlProcessInfoV1),
                ):
                    f = getattr(lib, fn_name, None)
                    if f is not None:
                        self._fn_gfx_procs = (f, cls)
                        break
                return
            except Exception:
                continue
        self._use_smi_fallback = True

    def close(self) -> None:
        self._bg_stop.set()
        if self._bg_thread is not None and self._bg_thread.is_alive():
            self._bg_thread.join(timeout=0.5)
        if self._nvml is not None:
            try:
                self._nvml.nvmlShutdown()
            except Exception:
                pass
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

        # Allocate slight headroom in case a process spawns between the two calls
        cap = count.value + 4
        arr = (struct_cls * cap)()
        c_cap = ctypes.c_uint(cap)
        rc = fn(handle, ctypes.byref(c_cap), arr)
        if rc != self.NVML_SUCCESS:
            return []

        results: list[GpuProcess] = []
        for entry in arr[: c_cap.value]:
            raw_mem = entry.usedGpuMemory
            vram_mib = 0.0 if raw_mem >= self.NVML_VALUE_NOT_AVAILABLE else raw_mem / (1024 * 1024)
            name, tag = _classify_process(int(entry.pid))
            results.append(
                GpuProcess(
                    pid=int(entry.pid),
                    name=name,
                    vram_mib=vram_mib,
                    kind=kind,
                    tag=tag,
                )
            )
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
                    and self._read_sys_str(Path(c) / "device" / "vendor").lower() == "0x1002"
                ]
                self._amd_cards_ts = now
            if not self._amd_cards:
                return nv_gpus
            amd_gpus = self._sample_amd_sysfs(
                start_index=len(nv_gpus),
                skip_tiny_igpu=bool(nv_gpus),
                card_dirs=self._amd_cards,
            )
            return nv_gpus + amd_gpus

        if sys.platform == "win32":
            extra = self._sample_windows_registry_gpus(
                start_index=len(nv_gpus),
                skip_nvidia=bool(nv_gpus),
                skip_tiny_igpu=bool(nv_gpus),
            )
            return nv_gpus + extra

        return nv_gpus

    def _sample_windows_registry_gpus(
        self,
        start_index: int = 0,
        skip_nvidia: bool = False,
        skip_tiny_igpu: bool = False,
    ) -> list[GpuMetrics]:
        """Zero-subprocess Windows display adapter discovery via HKLM registry (AMD/Intel fallback)."""
        if self._win_reg_cache is None:
            found: list[tuple[str, float]] = []
            try:
                import winreg  # type: ignore[import-not-found]

                base_key = r"SYSTEM\CurrentControlSet\Control\Class\{4d36e968-e325-11ce-bfc1-08002be10318}"
                with winreg.OpenKey(winreg.HKEY_LOCAL_MACHINE, base_key) as root:
                    for i in range(16):
                        try:
                            subname = winreg.EnumKey(root, i)
                        except OSError:
                            break
                        if not subname.isdigit():
                            continue
                        try:
                            with winreg.OpenKey(root, subname) as sub:
                                desc, _ = winreg.QueryValueEx(sub, "DriverDesc")
                                name = str(desc).strip()
                                if not name or "microsoft basic" in name.lower():
                                    continue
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
                                found.append((name, vram_bytes / (1024.0 * 1024.0)))
                        except OSError:
                            continue
            except Exception:
                pass
            self._win_reg_cache = found

        out: list[GpuMetrics] = []
        idx = start_index
        for name, vram_mib in self._win_reg_cache:
            low = name.lower()
            if skip_nvidia and "nvidia" in low:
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
        try:
            return path.read_text(encoding="utf-8", errors="ignore").strip()
        except OSError:
            return ""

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
            base = os.path.basename(card_dir)
            if "-" in base:  # skip connector entries like card0-DP-1
                continue
            dev = Path(card_dir) / "device"
            vendor = cls._read_sys_str(dev / "vendor").lower()
            if vendor != "0x1002":  # AMD
                continue
            vram_tot_s = cls._read_sys_str(dev / "mem_info_vram_total")
            vram_used_s = cls._read_sys_str(dev / "mem_info_vram_used")
            if not vram_tot_s.isdigit():
                continue
            vram_tot_mib = int(vram_tot_s) / (1024.0 * 1024.0)
            vram_used_mib = (int(vram_used_s) / (1024.0 * 1024.0)) if vram_used_s.isdigit() else 0.0
            # On hybrid rigs with discrete NVIDIA GPUs, skip tiny <1.5 GiB Ryzen integrated Radeon graphics
            if skip_tiny_igpu and vram_tot_mib < 1536.0:
                continue

            busy_s = cls._read_sys_str(dev / "gpu_busy_percent")
            util_gpu = float(busy_s) if busy_s.isdigit() else 0.0
            mem_busy_s = cls._read_sys_str(dev / "mem_busy_percent")
            util_mem = float(mem_busy_s) if mem_busy_s.isdigit() else 0.0

            temp_c: float | None = None
            power_w: float | None = None
            power_lim_w: float | None = None
            fan_pct: int | None = None
            for hw in sorted(glob.glob(str(dev / "hwmon" / "hwmon*"))):
                hwp = Path(hw)
                t_raw = cls._read_sys_str(hwp / "temp1_input")
                if t_raw.lstrip("-").isdigit():
                    tc = int(t_raw) / 1000.0
                    if 1.0 < tc < 120.0:
                        temp_c = tc
                p_raw = cls._read_sys_str(hwp / "power1_average") or cls._read_sys_str(hwp / "power1_input")
                if p_raw.isdigit():
                    power_w = int(p_raw) / 1_000_000.0
                pl_raw = cls._read_sys_str(hwp / "power1_cap")
                if pl_raw.isdigit() and int(pl_raw) > 0:
                    power_lim_w = int(pl_raw) / 1_000_000.0
                pwm_raw = cls._read_sys_str(hwp / "pwm1")
                pwm_max = cls._read_sys_str(hwp / "pwm1_max") or "255"
                if pwm_raw.isdigit() and pwm_max.isdigit() and int(pwm_max) > 0:
                    fan_pct = int(round((int(pwm_raw) / int(pwm_max)) * 100.0))
                break

            clk_mhz: int | None = None
            sclk_raw = cls._read_sys_str(dev / "pp_dpm_sclk")
            for ln in sclk_raw.splitlines():
                if "*" in ln:
                    m = re.search(r"(\d+)\s*Mhz", ln, re.I)
                    if m:
                        clk_mhz = int(m.group(1))
                        break

            prod = cls._read_sys_str(dev / "product_name") or f"AMD Radeon ({base})"
            short = re.sub(r"^AMD\s+", "", prod, flags=re.I)[:24]
            out.append(
                GpuMetrics(
                    index=idx,
                    name=prod,
                    short_name=short,
                    temp_c=temp_c,
                    util_gpu_pct=util_gpu,
                    util_mem_pct=util_mem,
                    vram_used_mib=vram_used_mib,
                    vram_total_mib=vram_tot_mib,
                    vram_free_mib=max(0.0, vram_tot_mib - vram_used_mib),
                    power_w=power_w,
                    power_limit_w=power_lim_w,
                    fan_pct=fan_pct,
                    clock_graphics_mhz=clk_mhz,
                )
            )
            idx += 1
        return out

    def _sample_nvml(self) -> list[GpuMetrics]:
        assert self._nvml is not None
        lib = self._nvml
        out: list[GpuMetrics] = []

        now = time.monotonic()
        for idx, handle, full_name, short_name in self._handles:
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

            # Power limit is nearly static; poll every 10s
            pl_hit = self._plim_cache.get(idx)
            if pl_hit is not None and pl_hit[1] > now:
                m.power_limit_w = pl_hit[0]
            else:
                lim = ctypes.c_uint(0)
                val_lim = (lim.value / 1000.0) if (self._fn_pwr_lim and self._fn_pwr_lim(handle, ctypes.byref(lim)) == 0) else None
                self._plim_cache[idx] = (val_lim, now + 10.0)
                m.power_limit_w = val_lim

            # Fan tachometer has multi-second thermal inertia and costs ~0.5-1ms/GPU; poll every 3s
            fan_hit = self._fan_cache.get(idx)
            if fan_hit is not None and fan_hit[1] > now:
                m.fan_pct = fan_hit[0]
            else:
                fan = ctypes.c_uint(0)
                val_fan = int(fan.value) if lib.nvmlDeviceGetFanSpeed(handle, ctypes.byref(fan)) == 0 else None
                self._fan_cache[idx] = (val_fan, now + 3.0)
                m.fan_pct = val_fan

            clk = ctypes.c_uint(0)
            if lib.nvmlDeviceGetClockInfo(handle, self.NVML_CLOCK_GRAPHICS, ctypes.byref(clk)) == 0:
                m.clock_graphics_mhz = int(clk.value)

            mclk = ctypes.c_uint(0)
            if lib.nvmlDeviceGetClockInfo(handle, self.NVML_CLOCK_MEM, ctypes.byref(mclk)) == 0:
                m.clock_mem_mhz = int(mclk.value)

            ps = ctypes.c_uint(0)
            if lib.nvmlDeviceGetPerformanceState(handle, ctypes.byref(ps)) == 0 and ps.value <= 15:
                m.pstate = f"P{ps.value}"

            # Combine compute + graphics processes, deduplicating by PID
            seen: dict[int, GpuProcess] = {}
            for proc in self._query_processes(handle, "compute") + self._query_processes(
                handle, "graphics"
            ):
                prev = seen.get(proc.pid)
                if prev is None or proc.vram_mib > prev.vram_mib:
                    seen[proc.pid] = proc
            m.processes = sorted(seen.values(), key=lambda p: p.vram_mib, reverse=True)
            out.append(m)

        return out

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

        def _f(tok: str) -> float | None:
            tok = tok.strip()
            if not tok or tok in ("[N/A]", "N/A", "[Not Supported]"):
                return None
            try:
                return float(tok)
            except ValueError:
                return None

        out: list[GpuMetrics] = []
        for line in proc.stdout.splitlines():
            parts = [p.strip() for p in line.split(",")]
            if len(parts) < 13:
                continue
            idx = int(_f(parts[0]) or 0)
            name = parts[1]
            fan_v = _f(parts[10])
            clk_v = _f(parts[11])
            out.append(
                GpuMetrics(
                    index=idx,
                    name=name,
                    short_name=shorten_gpu_name(name),
                    temp_c=_f(parts[2]),
                    util_gpu_pct=_f(parts[3]) or 0.0,
                    util_mem_pct=_f(parts[4]) or 0.0,
                    vram_used_mib=_f(parts[5]) or 0.0,
                    vram_total_mib=_f(parts[6]) or 0.0,
                    vram_free_mib=_f(parts[7]) or 0.0,
                    power_w=_f(parts[8]),
                    power_limit_w=_f(parts[9]),
                    fan_pct=int(fan_v) if fan_v is not None else None,
                    clock_graphics_mhz=int(clk_v) if clk_v is not None else None,
                    pstate=parts[12],
                )
            )
        return out
