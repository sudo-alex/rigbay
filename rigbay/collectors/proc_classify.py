"""Unified executable-basename process classification for GPU, DCC, LLM, and game workloads."""

from __future__ import annotations

from collections.abc import Sequence
from dataclasses import dataclass
import logging
from pathlib import Path
import re
import threading
import time

import psutil

logger = logging.getLogger(__name__)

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

_INTERPRETER_RE = re.compile(
    r"^(?:python(?:\d+(?:\.\d+)*)?|node|nodejs|ruby|perl|bash|sh|env|wine|wine64)$",
    re.IGNORECASE,
)
_WIN_EXE_CMD_RE = re.compile(
    r'^([A-Za-z]:[\\/][^\n"]*?\.exe|\\\\[^\n"]*?\.exe)(?=\s|$)(.*)$',
    re.IGNORECASE,
)
_STEAM_GAME_PATH_RE = re.compile(r"steamapps[/\\]common[/\\]", re.IGNORECASE)
_PYTHON_SKIP_ARG_FLAGS = frozenset({"-W", "-X", "--check-hash-based-pycs"})
_INTERP_STOP_FLAGS = frozenset({"-c", "-e"})

_FRIENDLY_PROCESS_LABELS: tuple[tuple[re.Pattern[str], str], ...] = (
    (re.compile(r"^vllm(?:\b|::|$)", re.IGNORECASE), "vLLM Engine"),
    (re.compile(r"unrealeditor", re.IGNORECASE), "Unreal Editor"),
    (re.compile(r"shadercompilewo", re.IGNORECASE), "ShaderCompiler"),
    (re.compile(r"^houdinifx$", re.IGNORECASE), "Houdini FX"),
    (re.compile(r"^(?:houdinicore|houdini)$", re.IGNORECASE), "Houdini"),
    (re.compile(r"^hindie$", re.IGNORECASE), "Houdini Indie"),
    (re.compile(r"^hython$", re.IGNORECASE), "Hython"),
    (re.compile(r"^karma$", re.IGNORECASE), "Karma XPU"),
    (re.compile(r"^husk$", re.IGNORECASE), "Husk USD"),
    (re.compile(r"^nuke\d*(?:\.\d+)?$|^nukex$|^nukestudio$", re.IGNORECASE), "Nuke"),
    (re.compile(r"^resolve$", re.IGNORECASE), "DaVinci Resolve"),
    (re.compile(r"^blender$", re.IGNORECASE), "Blender"),
    (re.compile(r"^maya(?:\.bin|batch)?$", re.IGNORECASE), "Maya"),
)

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
_LLAMA_SERVER_RE = re.compile(r"(?<![a-z0-9_-])llama[-_]?server(?![a-z0-9_-])", re.IGNORECASE)
_LLAMA_SWAP_RE = re.compile(r"(?<![a-z0-9_-])llama[-_]?swap(?![a-z0-9_-])", re.IGNORECASE)
_VLLM_EXEC_RE = re.compile(r"(?<![a-z0-9_-])vllm(?![a-z0-9_-])", re.IGNORECASE)

_PROC_CLASS_CACHE: dict[int, tuple[str, str, float]] = {}
_PROC_CLASS_LOCK = threading.Lock()


@dataclass(frozen=True)
class ProcessTargets:
    comm_base: str
    argv0: str
    argv0_base: str
    interp_target: str
    interp_base: str
    args: tuple[str, ...]
    exec_hay: str


def _basename_no_ext(tok: str) -> str:
    s = (tok or "").strip().strip("\"'")
    if not s:
        return ""
    base = s.replace("\\", "/").rstrip("/").rsplit("/", 1)[-1]
    return base[:-4] if base.lower().endswith(".exe") else base


def _split_cmdline(cmdline: str | Sequence[str]) -> list[str]:
    if not cmdline:
        return []
    if not isinstance(cmdline, str):
        return [str(a) for a in cmdline if a]
    s = cmdline.strip()
    if not s:
        return []
    if s[0] in ('"', "'"):
        end = s.find(s[0], 1)
        if end > 0:
            return [s[1:end], *s[end + 1 :].split()]
    m = _WIN_EXE_CMD_RE.match(s)
    if m:
        return [m.group(1), *m.group(2).split()]
    return s.split()


def is_known_interpreter(name: str) -> bool:
    return bool(name and _INTERPRETER_RE.match(name))


def _resolve_env_interp(args: list[str]) -> tuple[int, str] | tuple[str, str]:
    idx = 1
    while idx < len(args):
        tok = args[idx]
        if tok == "--":
            idx += 1
            break
        if tok.startswith("-") or ("=" in tok and not tok.startswith(("/", "\\"))):
            idx += 1
            continue
        break
    if idx >= len(args):
        return "", ""
    cmd_tok = args[idx]
    cmd_base = _basename_no_ext(cmd_tok)
    if not is_known_interpreter(cmd_base):
        return cmd_tok, cmd_base
    return idx + 1, cmd_base.lower()


def _find_interp_script(args: list[str], start_idx: int, is_py: bool) -> tuple[str, str]:
    j = start_idx
    while j < len(args):
        tok = args[j]
        if tok == "--":
            return (args[j + 1], _basename_no_ext(args[j + 1])) if j + 1 < len(args) else ("", "")
        if is_py and tok == "-m" and j + 1 < len(args):
            return args[j + 1], _basename_no_ext(args[j + 1])
        if is_py and tok in _PYTHON_SKIP_ARG_FLAGS:
            j += 2
            continue
        if tok in _INTERP_STOP_FLAGS:
            return "", ""
        if tok.startswith("-"):
            j += 1
            continue
        return tok, _basename_no_ext(tok)
    return "", ""


def _extract_interp_target(args: list[str]) -> tuple[str, str]:
    """Extract target module/script when argv[0] is a known interpreter."""
    if not args:
        return "", ""
    interp = _basename_no_ext(args[0]).lower()
    if not is_known_interpreter(interp):
        return "", ""
    if interp == "env":
        resolved = _resolve_env_interp(args)
        if isinstance(resolved[0], str):
            return resolved
        start_idx, interp = resolved
    else:
        start_idx = 1
    return _find_interp_script(args, start_idx, interp.startswith("python"))


def extract_process_targets(comm: str, cmdline: str | Sequence[str] = "") -> ProcessTargets:
    """Extract executable basenames and interpreter-only target from process comm + cmdline."""
    comm_base = _basename_no_ext(comm)
    args = _split_cmdline(cmdline)
    argv0 = args[0] if args else ""
    argv0_base = _basename_no_ext(argv0)
    interp_target, interp_base = _extract_interp_target(args)
    parts: list[str] = []
    for p in (comm_base, argv0_base, interp_target, interp_base):
        if p and p not in parts:
            parts.append(p)
    return ProcessTargets(
        comm_base=comm_base,
        argv0=argv0,
        argv0_base=argv0_base,
        interp_target=interp_target,
        interp_base=interp_base,
        args=tuple(args),
        exec_hay=" ".join(parts),
    )


def classify_process_tag(comm: str, cmdline: str | Sequence[str] = "") -> str:
    """Classify a process as 'LLM', 'DCC', 'GAME', or '' without matching arbitrary args or idle Steam."""
    targets = extract_process_targets(comm, cmdline)
    hay = targets.exec_hay
    if not hay:
        return ""
    if LLM_PATTERNS.search(hay):
        return "LLM"
    if DCC_PATTERNS.search(hay):
        return "DCC"
    if targets.comm_base.lower() in _IDLE_GAME_CLIENTS or targets.argv0_base.lower() in _IDLE_GAME_CLIENTS:
        return ""
    if GAME_PATTERNS.search(hay):
        return "GAME"
    if _STEAM_GAME_PATH_RE.search(targets.argv0) or _STEAM_GAME_PATH_RE.search(targets.interp_target):
        return "GAME"
    return ""


def classify_dcc_app(comm: str, cmdline: str | Sequence[str] = "") -> tuple[str, str]:
    """Identify VFX/3D DCC app and pipeline role from executable basename + interpreter target."""
    targets = extract_process_targets(comm, cmdline)
    candidates = [c for c in (targets.comm_base, targets.argv0_base, targets.interp_base, targets.interp_target) if c]
    if not candidates:
        return "", ""
    cmdline_str = cmdline if isinstance(cmdline, str) else " ".join(str(a) for a in cmdline)
    for rx, app_name, role in _DCC_RULES:
        if app_name == "Arnold":
            kick_hit = any(_ARNOLD_KICK_RE.match(c) for c in (targets.comm_base, targets.argv0_base, targets.interp_base))
            if kick_hit and (_ARNOLD_HINT_RE.search(targets.argv0) or _ARNOLD_HINT_RE.search(cmdline_str)):
                return app_name, role
            continue
        if any(rx.search(c) for c in candidates):
            return app_name, role
    return "", ""


def classify_llm_engine_from_args(args: list[str]) -> str:
    """Identify local LLM server engine from executable basename / interpreter target only."""
    targets = extract_process_targets("", args)
    exec_parts = " ".join(p for p in (targets.argv0_base, targets.interp_target, targets.interp_base) if p)
    if not exec_parts:
        return ""
    low_args = [a.lower() for a in args]
    if _VLLM_EXEC_RE.search(exec_parts) and (
        "vllm::enginecore" in targets.argv0_base.lower()
        or "serve" in low_args
        or "api_server" in exec_parts.lower()
        or "enginecore" in exec_parts.lower()
    ):
        return "vLLM"
    if _LLAMA_SERVER_RE.search(exec_parts):
        return "llama.cpp"
    if _LLAMA_SWAP_RE.search(exec_parts):
        return "llama-swap"
    if (targets.argv0_base.lower() == "ollama" or targets.interp_base.lower() == "ollama") and "serve" in low_args[1:4]:
        return "Ollama"
    return ""


def _match_friendly_label(targets: ProcessTargets, tag: str) -> str:
    for cand in (targets.comm_base, targets.argv0_base, targets.interp_base):
        if not cand:
            continue
        for rx, friendly in _FRIENDLY_PROCESS_LABELS:
            if rx.search(cand):
                return friendly
    if tag == "LLM" and targets.interp_target:
        m = LLM_PATTERNS.search(targets.interp_target)
        if m:
            return "vLLM Engine" if m.group(1).lower() == "vllm" else m.group(1)
    return ""


def friendly_process_label(targets: ProcessTargets, tag: str, pid: int) -> str:
    """Map classified executable basename / interpreter target to a clean HUD display label."""
    if tag in ("LLM", "DCC"):
        hit = _match_friendly_label(targets, tag)
        if hit:
            return hit
    base = targets.comm_base or targets.argv0_base or f"pid:{pid}"
    if is_known_interpreter(base) and targets.interp_target:
        return (_basename_no_ext(targets.interp_target) or targets.interp_target)[:24]
    return base


def _read_pid_comm_and_args(pid: int, is_linux: bool) -> tuple[str, list[str]]:
    if is_linux:
        comm = ""
        cmdline_args: list[str] = []
        try:
            comm = Path(f"/proc/{pid}/comm").read_text(encoding="utf-8", errors="ignore").strip()
        except OSError as exc:
            logger.debug("Reading /proc/%d/comm failed: %s", pid, exc)
        try:
            raw = Path(f"/proc/{pid}/cmdline").read_bytes()
            cmdline_args = [a for a in raw.decode("utf-8", errors="ignore").split("\x00") if a]
        except OSError as exc:
            logger.debug("Reading /proc/%d/cmdline failed: %s", pid, exc)
        return comm, cmdline_args

    try:
        proc = psutil.Process(pid)
        comm = (proc.name() or "").strip()
        try:
            return comm, [str(a) for a in (proc.cmdline() or []) if a]
        except (psutil.Error, OSError) as exc:
            logger.debug("Reading cmdline for PID %d failed: %s", pid, exc)
            return comm, ([comm] if comm else [])
    except (psutil.Error, OSError, ValueError) as exc:
        logger.debug("Inspecting PID %d failed: %s", pid, exc)
        return "", []


def classify_pid(pid: int, is_linux: bool) -> tuple[str, str]:
    """Read process name and cmdline cleanly, returning cached (display_label, tag) for 5s per PID."""
    now = time.monotonic()
    with _PROC_CLASS_LOCK:
        hit = _PROC_CLASS_CACHE.get(pid)
        if hit is not None and hit[2] > now:
            return hit[0], hit[1]
        if len(_PROC_CLASS_CACHE) > 128:
            for k in [k for k, v in _PROC_CLASS_CACHE.items() if v[2] <= now]:
                del _PROC_CLASS_CACHE[k]
            if len(_PROC_CLASS_CACHE) > 512:
                _PROC_CLASS_CACHE.clear()

    comm, cmdline_args = _read_pid_comm_and_args(pid, is_linux)
    targets = extract_process_targets(comm, cmdline_args)
    tag = classify_process_tag(comm, cmdline_args)
    label = friendly_process_label(targets, tag, pid)
    with _PROC_CLASS_LOCK:
        _PROC_CLASS_CACHE[pid] = (label, tag, now + 5.0)
    return label, tag
