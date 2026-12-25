"""Command palette catalog and command dispatch for RigbayWindow."""

from __future__ import annotations

from collections.abc import Callable
from typing import Any

from ..theme import DESIGN_ORDER, PALETTE_ORDER, get_design, get_theme

_STATIC_PALETTE_COMMANDS: tuple[tuple[str, str, str], ...] = (
    ("act:bar", "Toggle Slim 42px Edge Dock Bar (B)", "bar dock ticker slim horizontal"),
    ("act:peaks", "Toggle Session Benchmark Peak-Hold Strip (P)", "peaks benchmark highs lows"),
    ("act:copy_peaks", "Copy Session Peak Markdown Report", "copy report markdown benchmark"),
    ("act:reset_peaks", "Reset Session Peaks", "reset clear peaks"),
    ("act:reclaim", "Open Reclaimable Space & DCC Cache Advisor", "reclaim clean nuke houdini cache kernels"),
    ("act:procs_ram", "Open Top Processes & DCC (Sort: RAM)", "processes top dcc nuke houdini unreal ram"),
    ("act:procs_vram", "Open Top Processes & DCC (Sort: VRAM)", "processes vram gpu"),
    ("act:procs_cpu", "Open Top Processes & DCC (Sort: CPU)", "processes cpu shaders"),
    ("act:cpu_htop", "CPU Cores → htop Multi-Column Bars", "cpu core htop bars usr sys iowait"),
    ("act:cpu_heat", "CPU Cores → High-Core Heatmap Grid (up to 256T+)", "cpu core heatmap threadripper epyc high core"),
    ("act:cpu_eq", "CPU Cores → Compact Spectrum Equalizer", "cpu core eq equalizer"),
    ("act:snap_tr", "Snap Window → Top-Right", "snap position corner tr top right"),
    ("act:snap_tl", "Snap Window → Top-Left", "snap position corner tl top left"),
    ("act:snap_br", "Snap Window → Bottom-Right", "snap position corner br bottom right"),
    ("act:snap_bl", "Snap Window → Bottom-Left", "snap position corner bl bottom left"),
    ("act:auto_profile", "Toggle Workload Auto-Profile Switching", "auto profile game dcc llm"),
    ("act:aura", "Toggle Reactive Telemetry Aura", "aura glow beam thermal"),
    ("act:tray", "Toggle System Tray Icon", "tray icon systray minimize"),
    ("act:trans_off", "Transparency → Off (100% Solid Opaque)", "transparency off solid opaque disable"),
    ("act:trans_glass", "Transparency → Glass (Per-Pixel Translucent)", "transparency glass translucent on enable"),
    ("act:bg_choose", "Background Image → Choose Image File…", "background wallpaper image terminator backdrop"),
    ("act:bg_clear", "Background Image → Clear Custom Image", "background clear remove image"),
    ("act:bg_blur", "Background Image → Toggle Soft Readability Blur", "background blur readability noise"),
    ("bg_preset:none", "Backdrop Texture → None (Clean Glass)", "background texture none clean"),
    ("bg_preset:blueprint", "Backdrop Texture → Subtle Blueprint Grid", "background texture blueprint grid"),
    ("bg_preset:hexmesh", "Backdrop Texture → Subtle NERV Hex Mesh", "background texture hex mesh"),
    ("bg_preset:starfield", "Backdrop Texture → Subtle Starfield Dust", "background texture starfield space"),
    ("bg_preset:topo", "Backdrop Texture → Subtle Topo Contours", "background texture topo contours"),
    ("act:llm_key", "Set Local LLM API Key…", "llm api key llama-swap vllm"),
    ("act:help", "Show Keybindings & DCC/LLM Help (?)", "help shortcuts keys"),
)

_WINDOWS_LHM_COMMAND: tuple[str, str, str] = (
    "act:win_lhm",
    "Windows Temps & Fans Setup (LibreHardwareMonitor)…",
    "windows temp fan librehardwaremonitor lhm sensor setup download",
)

_PALETTE_SIMPLE_ACTS: dict[str, Callable[[Any], Any]] = {
    "act:bar": lambda w: w.toggle_dock_mode(),
    "act:peaks": lambda w: w.toggle_peaks(),
    "act:copy_peaks": lambda w: w.copy_peak_report(),
    "act:reset_peaks": lambda w: w.reset_peaks(),
    "act:reclaim": lambda w: w._jump_to_reclaim(),
    "act:procs_ram": lambda w: w._jump_to_processes("ram"),
    "act:procs_vram": lambda w: w._jump_to_processes("vram"),
    "act:procs_cpu": lambda w: w._jump_to_processes("cpu"),
    "act:cpu_htop": lambda w: w._select_cpu_view("htop"),
    "act:cpu_heat": lambda w: w._select_cpu_view("heat"),
    "act:cpu_eq": lambda w: w._select_cpu_view("eq"),
    "act:auto_profile": lambda w: w.toggle_auto_profile(),
    "act:aura": lambda w: w.toggle_reactive_aura(),
    "act:tray": lambda w: w.toggle_tray(),
    "act:trans_off": lambda w: w.set_opacity_mode("off"),
    "act:trans_glass": lambda w: w._activate_glass_from_palette(),
    "act:bg_choose": lambda w: w.choose_background_image(),
    "act:bg_clear": lambda w: w.set_background_image(""),
    "act:bg_blur": lambda w: w.toggle_background_blur(),
    "act:llm_key": lambda w: w.set_llm_api_key_prompt(),
    "act:win_lhm": lambda w: w.show_windows_lhm_setup(),
    "act:help": lambda w: w.toggle_help_overlay(),
}


def build_palette_commands(win: Any, *, is_windows: bool) -> list[tuple[str, str, str]]:
    """Build the fuzzy command palette entries for the current window state."""
    cmds: list[tuple[str, str, str]] = []
    for did in DESIGN_ORDER:
        d = get_design(did)
        cmds.append((f"design:{did}", f"UI Design → {d.name}", f"design ui theme {did} {d.subtitle}"))
    for pname, pspec in win.all_profiles().items():
        cmds.append((f"profile:{pname}", f"Profile → {pname}", f"profile preset {pspec.get('description', '')}"))
    for pid in PALETTE_ORDER:
        p = get_theme(pid, win._cfg.accent_override, win._cfg.design)
        cmds.append((f"palette:{pid}", f"Palette → {p.name}", f"color palette {pid}"))
    for vname in win._all_views().keys():
        cmds.append((f"view:{vname}", f"View → {vname}", f"view layout {vname}"))
    cmds.extend(_STATIC_PALETTE_COMMANDS)
    if is_windows:
        cmds.append(_WINDOWS_LHM_COMMAND)
    return cmds


def execute_palette_command(win: Any, cid: str, _query: str = "") -> None:
    """Dispatch a command ID selected from the fuzzy command palette."""
    handler = _PALETTE_SIMPLE_ACTS.get(cid)
    if handler is not None:
        handler(win)
        return
    if cid.startswith("act:snap_"):
        win.snap_to_corner(cid.rsplit("_", 1)[1])
        return
    prefix_handlers: dict[str, Callable[[str], Any]] = {
        "design:": lambda arg: win.set_design(arg),
        "palette:": lambda arg: win.set_palette(arg),
        "profile:": lambda arg: win.apply_profile(arg),
        "view:": lambda arg: win.apply_view(arg),
        "opacity:": lambda arg: win.set_opacity(int(arg) / 100.0),
        "bg_preset:": lambda arg: win.set_background_preset(arg),
    }
    prefix, sep, arg = cid.partition(":")
    if sep and f"{prefix}:" in prefix_handlers:
        prefix_handlers[f"{prefix}:"](arg)
