"""Composite profile application and workload Auto-Profile state machine for RigbayWindow."""

from __future__ import annotations

from typing import Any

from ..config import RigbayConfig
from ..theme import get_design, get_theme


def apply_profile_opacity(cfg: RigbayConfig, spec: dict[str, Any]) -> None:
    """Apply validated opacity_mode and opacity fields from a composite profile spec."""
    if "opacity_mode" in spec:
        om = str(spec["opacity_mode"] or "").strip().lower()
        om = "glass" if om in ("auto", "both", "pseudo") else ("off" if om in ("solid", "none") else om)
        if om in ("glass", "window", "off"):
            cfg.opacity_mode = om
            if om == "off":
                cfg.opacity = 1.0
    if "opacity" not in spec or cfg.opacity_mode == "off":
        return
    raw_op = spec["opacity"]
    if isinstance(raw_op, bool):
        return
    try:
        val_op = float(raw_op)
    except (ValueError, TypeError, OverflowError):
        return
    if val_op == val_op and abs(val_op) != float("inf"):
        cfg.opacity = max(0.25, min(1.0, val_op))


def apply_profile_view_state(
    win: Any, spec: dict[str, Any], use_anim: bool, expanded_override: dict[str, bool] | None
) -> None:
    """Apply either a profile's view name or an explicit saved expanded-state snapshot."""
    if expanded_override is None:
        if "view" in spec:
            win._apply_view_state(str(spec["view"]), animate=use_anim)
        return
    win._cfg.active_view = str(spec.get("view", win._cfg.active_view))
    win._cfg.expanded = dict(expanded_override)
    for mid, sec in win._sections.items():
        if mid in expanded_override:
            sec.set_expanded(bool(expanded_override[mid]), animate=use_anim, emit_signal=False)
    for vname, btn in win._view_btns.items():
        btn.setChecked(vname == win._cfg.active_view)
    if not use_anim and win._cfg.auto_fit:
        win.fit_height_to_content()


def apply_profile_spec(
    win: Any,
    pname: str,
    spec: dict[str, Any],
    animate: bool | None = None,
    persist: bool = True,
    expanded_override: dict[str, bool] | None = None,
) -> None:
    """Atomically apply a composite profile spec (single save, tray rebuild, and transparency pass)."""
    win._cfg.active_profile = pname
    if "design" in spec:
        win._cfg.design = str(spec["design"])
        win._design = get_design(win._cfg.design)
    if "palette" in spec:
        win._cfg.palette = str(spec["palette"])
    win._palette = get_theme(win._cfg.palette, win._cfg.accent_override, win._cfg.design)
    apply_profile_opacity(win._cfg, spec)
    if "window_mode" in spec and spec["window_mode"] in ("top", "float", "desktop"):
        win._cfg.window_mode = str(spec["window_mode"])

    prev_dock = win._cfg.dock_mode
    if "dock_mode" in spec:
        win._cfg.dock_mode = bool(spec["dock_mode"])

    win._sync_mode_buttons()
    win._apply_design_and_theme()
    use_anim = False if animate is None else animate
    apply_profile_view_state(win, spec, use_anim, expanded_override)

    if win._cfg.dock_mode != prev_dock:
        win._apply_window_flags(apply_transparency=False)
        if win._cfg.dock_mode:
            win._enter_dock_mode_ui()
        else:
            win._exit_dock_mode_ui()
        win._apply_transparency()
    else:
        win._apply_window_flags(apply_transparency=True)
    if persist:
        win._cfg.save()
    win._rebuild_tray_menu()


def build_auto_baseline(win: Any) -> dict[str, Any]:
    """Snapshot the current user configuration before an ephemeral Auto-Profile switch."""
    return {
        "active_profile": win._cfg.active_profile,
        "design": win._cfg.design,
        "palette": win._cfg.palette,
        "view": win._cfg.active_view,
        "expanded": {mid: sec.is_expanded for mid, sec in win._sections.items()},
        "opacity": win._cfg.opacity,
        "opacity_mode": win._cfg.opacity_mode,
        "window_mode": win._cfg.window_mode,
        "dock_mode": win._cfg.dock_mode,
    }


def handle_auto_profile(win: Any, workload: str) -> None:
    """Advance the Auto-Profile hysteresis state machine on detected workload changes."""
    if not win._cfg.auto_profile or win._auto_profile_paused:
        return
    if workload == win._auto_active_workload:
        win._auto_pending_workload, win._auto_pending_ticks = workload, 0
        return
    if workload != win._auto_pending_workload:
        win._auto_pending_workload, win._auto_pending_ticks = workload, 1
        return
    win._auto_pending_ticks += 1
    if win._auto_pending_ticks < (6 if workload == "IDLE" else 2):
        return

    win._auto_active_workload = workload
    win._auto_pending_ticks = 0
    if workload == "IDLE":
        if win._auto_saved_baseline is None:
            return
        base = win._auto_saved_baseline
        win._auto_saved_baseline = None
        apply_profile_spec(
            win, str(base.get("active_profile", "")), base, animate=False, persist=False, expanded_override=base.get("expanded")
        )
        return
    prof = {
        "GAME": win._cfg.auto_profile_game,
        "DCC": win._cfg.auto_profile_dcc,
        "LLM": win._cfg.auto_profile_llm,
    }.get(workload, "")
    if not prof:
        return
    cand_baseline = win._auto_saved_baseline or build_auto_baseline(win)
    if win.apply_profile(prof, animate=False, persist=False):
        win._auto_saved_baseline = cand_baseline


def build_custom_profile_dict(win: Any) -> dict[str, Any]:
    """Build a serializable custom composite profile dict from current window state."""
    return {
        "description": f"{win._design.name} · {win._cfg.active_view} · {int(round(win._cfg.opacity * 100))}%",
        "design": win._cfg.design,
        "palette": win._cfg.palette,
        "view": win._cfg.active_view,
        "opacity": win._cfg.opacity,
        "opacity_mode": win._cfg.opacity_mode,
        "window_mode": win._cfg.window_mode,
        "dock_mode": win._cfg.dock_mode,
    }
