"""
Rigbay Live Verification & Visual Comparison Toolkit (`rigbay-verify`).

Modes:
  --live                 Run pixel-truth transparency & click-collapse tests on your live desktop,
                         capturing ACTUAL root framebuffer pixels behind Rigbay and generating a
                         side-by-side comparison PNG + JSON diagnostic report.
  --offline              Run headless reference verification (for CI / sandboxed builds) and emit
                         a reference baseline PNG + JSON scorecard.
  --compare REF LIVE     Compare any reference PNG against any live screenshot, computing MAE,
                         per-channel drift, and emitting a 3-panel visual diff sheet.
"""

from __future__ import annotations

import argparse
import json
import os
import shutil
import subprocess
import sys
import time
from dataclasses import asdict, dataclass
from pathlib import Path

from PyQt6.QtCore import QPoint, QRect, Qt
from PyQt6.QtGui import QColor, QFont, QImage, QPainter, QSurfaceFormat
from PyQt6.QtTest import QTest
from PyQt6.QtWidgets import QApplication, QWidget

from ..config import RigbayConfig
from ..platform_os import IS_LINUX
from ..theme import pick_mono_font_family
from ..x11_effects import (
    X11DiagInfo,
    active_qt_platform,
    get_physical_window_rect,
    grab_x11_root_region,
    inspect_x11_window,
    is_wayland_platform,
)

# High-contrast alternating checkerboard colors for unambiguous mathematical bleed measurement
COLOR_A = QColor(255, 0, 212)   # Magenta (high R, zero G, high B)
COLOR_B = QColor(0, 240, 255)   # Cyan    (zero R, high G, high B)
TILE_SIZE = 48


def _paint_checkerboard(p: QPainter, w: int, h: int) -> None:
    for y in range(0, h, TILE_SIZE):
        for x in range(0, w, TILE_SIZE):
            even = ((x // TILE_SIZE) + (y // TILE_SIZE)) % 2 == 0
            p.fillRect(x, y, TILE_SIZE, TILE_SIZE, COLOR_A if even else COLOR_B)


class _CalibrationBackdrop(QWidget):
    """High-contrast Magenta/Cyan checkerboard placed strictly behind Rigbay during live tests."""

    def __init__(self, x: int, y: int, w: int, h: int) -> None:
        super().__init__(
            None,
            Qt.WindowType.Window | Qt.WindowType.FramelessWindowHint | Qt.WindowType.WindowStaysOnTopHint,
        )
        self.setWindowTitle("Rigbay Calibration Backdrop")
        self.setGeometry(x, y, w, h)

    def paintEvent(self, event) -> None:  # noqa: N802
        p = QPainter(self)
        _paint_checkerboard(p, self.width(), self.height())


@dataclass
class ModeResult:
    mode: str
    opacity_requested: float
    internal_alpha_avg: float      # 0..255 from win.grab()
    live_bleed_pct: float          # 0..100% measured from real root capture (or simulated in offline)
    sim_vs_live_mae: float         # 0..255 mean absolute RGB error between simulated & live capture
    x11_depth: int
    x11_compositor_active: bool
    x11_opacity_atom_pct: float | None
    passed: bool
    diagnosis: str


def _run_cmd(cmd: list[str], timeout: float = 2.0) -> str:
    try:
        proc = subprocess.run(cmd, capture_output=True, text=True, timeout=timeout, check=False)
        return (proc.stdout or proc.stderr or "").strip()
    except (OSError, subprocess.TimeoutExpired):
        return ""


def _run_capture_tool(cmd: list[str], tmp_png: Path) -> QImage | None:
    try:
        rc = subprocess.run(cmd, capture_output=True, timeout=5, check=False)
        if rc.returncode != 0 or not tmp_png.exists():
            return None
        img = QImage(str(tmp_png))
        return None if img.isNull() else img.convertToFormat(QImage.Format.Format_ARGB32)
    except (OSError, subprocess.TimeoutExpired):
        return None


def _capture_live_screen_region(x: int, y: int, w: int, h: int, tmp_png: Path) -> QImage | None:
    """Capture actual composited pixels visible on the monitor at (x, y, w, h)."""
    if is_wayland_platform():
        if not shutil.which("spectacle"):
            return None
        full = _run_capture_tool(["spectacle", "-b", "-n", "-f", "-o", str(tmp_png)], tmp_png)
        if full is None:
            return None
        cropped = full.copy(x, y, w, h)
        return None if cropped.isNull() else cropped.convertToFormat(QImage.Format.Format_ARGB32)

    if shutil.which("import"):
        img = _run_capture_tool(["import", "-window", "root", "-crop", f"{w}x{h}+{x}+{y}", str(tmp_png)], tmp_png)
        if img is not None:
            return img

    if shutil.which("scrot"):
        img = _run_capture_tool(["scrot", "-a", f"{x},{y},{w},{h}", "-o", str(tmp_png)], tmp_png)
        if img is not None:
            return img

    scr = QApplication.primaryScreen()
    if scr is None:
        return None
    pm = scr.grabWindow(0, x, y, w, h)
    return None if pm.isNull() else pm.toImage().convertToFormat(QImage.Format.Format_ARGB32)


def _argb_memory(img: QImage) -> tuple[QImage, memoryview, int]:
    argb = img if img.format() == QImage.Format.Format_ARGB32 else img.convertToFormat(QImage.Format.Format_ARGB32)
    ptr = argb.constBits()
    if ptr is None:
        raise RuntimeError("QImage has no pixel buffer")
    ptr.setsize(argb.sizeInBytes())
    return argb, memoryview(ptr), argb.bytesPerLine()


def _measure_checkerboard_bleed(img: QImage) -> float:
    """
    Measure genuine see-through bleed-through (%) across Magenta vs Cyan tiles.
    On Magenta tiles, (R - G) = +255 on bare backdrop; on Cyan tiles, (R - G) = -240.
    The delta between median/mean (R - G) on Magenta vs Cyan tiles divided by 495.0
    gives an exact, text-resistant percentage of backdrop visibility!
    """
    if img.isNull() or img.width() < TILE_SIZE * 2 or img.height() < TILE_SIZE * 2:
        return 0.0
    w, h = img.width(), img.height()
    _argb, mv, stride = _argb_memory(img)
    r_off, g_off = (2, 1) if sys.byteorder == "little" else (1, 2)
    rg_a: list[int] = []
    rg_b: list[int] = []

    # Sample the lower interior region (dense dark glass background, below header)
    y0 = int(h * 0.22)
    y1 = int(h * 0.92)
    x0 = 16
    x1 = w - 16
    tile_x = [x // TILE_SIZE for x in range(x0, x1, 4)]
    for y in range(y0, y1, 4):
        base = y * stride
        r_vals = mv[base + x0 * 4 + r_off : base + x1 * 4 : 16]
        g_vals = mv[base + x0 * 4 + g_off : base + x1 * 4 : 16]
        ty = y // TILE_SIZE
        for tx, r_val, g_val in zip(tile_x, r_vals, g_vals, strict=False):
            diff = r_val - g_val
            if (tx + ty) % 2 == 0:
                rg_a.append(diff)
            else:
                rg_b.append(diff)

    if not rg_a or not rg_b:
        return 0.0
    rg_a.sort()
    rg_b.sort()
    # Median resists bright phosphor text & bars overlaid on top of the glass
    med_a = rg_a[len(rg_a) // 2]
    med_b = rg_b[len(rg_b) // 2]
    raw_delta = max(0.0, float(med_a - med_b))
    # Pure unobstructed backdrop has delta ~ 495 (255 - (-240))
    return round(min(100.0, (raw_delta / 495.0) * 100.0), 1)


def _measure_internal_bg_alpha(qt_grab: QImage) -> float:
    """Sample median alpha of Rigbay's own ARGB offscreen image in interior glass zones."""
    w, h = qt_grab.width(), qt_grab.height()
    if w <= 36 or h < 4:
        return 255.0
    _argb, mv, stride = _argb_memory(qt_grab)
    a_off = 3 if sys.byteorder == "little" else 0
    alphas: list[int] = []
    x_start = 18 * 4 + a_off
    x_end = (w - 18) * 4
    for y in range(int(h * 0.25), int(h * 0.92), 5):
        base = y * stride
        alphas.extend(mv[base + x_start : base + x_end : 20])
    if not alphas:
        return 255.0
    alphas.sort()
    return float(alphas[len(alphas) // 2])


def _composite_reference(backdrop: QImage, qt_grab: QImage, win_opacity: float) -> QImage:
    out = backdrop.convertToFormat(QImage.Format.Format_ARGB32).copy()
    p = QPainter(out)
    p.setOpacity(max(0.0, min(1.0, win_opacity)))
    p.drawImage(0, 0, qt_grab)
    p.end()
    return out


def _image_mae_and_heatmap(img_a: QImage, img_b: QImage) -> tuple[float, QImage]:
    """Compute Mean Absolute RGB Error and a 3x amplified diff heatmap image."""
    a, mv_a, stride_a = _argb_memory(img_a)
    b = img_b if img_b.format() == QImage.Format.Format_ARGB32 else img_b.convertToFormat(QImage.Format.Format_ARGB32)
    if a.size() != b.size():
        b = b.scaled(a.size(), Qt.AspectRatioMode.IgnoreAspectRatio, Qt.TransformationMode.SmoothTransformation)
    b, mv_b, stride_b = _argb_memory(b)

    w, h = a.width(), a.height()
    heat_buf = bytearray(w * h * 4)
    b_off, g_off, r_off, a_off = (0, 1, 2, 3) if sys.byteorder == "little" else (3, 2, 1, 0)
    total = 0
    row_bytes = w * 4

    for y in range(h):
        ra = mv_a[y * stride_a : y * stride_a + row_bytes]
        rb = mv_b[y * stride_b : y * stride_b + row_bytes]
        hb_off = y * row_bytes
        for px in range(0, row_bytes, 4):
            dr = abs(ra[px + r_off] - rb[px + r_off])
            dg = abs(ra[px + g_off] - rb[px + g_off])
            db = abs(ra[px + b_off] - rb[px + b_off])
            avg = (dr + dg + db) // 3
            total += avg
            amp = 255 if avg * 3 > 255 else avg * 3
            dst = hb_off + px
            heat_buf[dst + r_off] = amp
            g_val = int(amp * 0.55)
            heat_buf[dst + g_off] = 255 if g_val > 255 else g_val
            b_val = 90 - amp // 3
            heat_buf[dst + b_off] = 20 if b_val < 20 else b_val
            heat_buf[dst + a_off] = 255

    heat = QImage(bytes(heat_buf), w, h, row_bytes, QImage.Format.Format_ARGB32).copy()
    mae = round(total / max(1, w * h), 2)
    return mae, heat


def _build_comparison_sheet(
    panels: list[tuple[str, QImage]],
    scorecard_lines: list[str],
    out_path: Path,
) -> None:
    """Assemble labeled side-by-side comparison PNG with diagnostic scorecard footer."""
    pad = 14
    hdr_h = 26
    foot_h = 20 + len(scorecard_lines) * 16 + 10
    pw = max(img.width() for _, img in panels)
    ph = max(img.height() for _, img in panels)
    total_w = pad + len(panels) * (pw + pad)
    total_h = pad + hdr_h + ph + pad + foot_h

    sheet = QImage(total_w, total_h, QImage.Format.Format_ARGB32)
    sheet.fill(QColor("#0a0e12"))
    p = QPainter(sheet)
    mono = pick_mono_font_family()
    p.setFont(QFont(mono, 9, QFont.Weight.Bold))

    for i, (label, img) in enumerate(panels):
        x = pad + i * (pw + pad)
        y = pad
        p.setPen(QColor("#52ffa8"))
        p.drawText(QRect(x, y, pw, hdr_h - 4), Qt.AlignmentFlag.AlignLeft | Qt.AlignmentFlag.AlignVCenter, label)
        scaled = img if (img.width() == pw and img.height() == ph) else img.scaled(pw, ph, Qt.AspectRatioMode.KeepAspectRatio)
        p.drawImage(x, y + hdr_h, scaled)
        p.setPen(QColor("#2c6b4b"))
        p.drawRect(x, y + hdr_h, scaled.width(), scaled.height())

    fy = pad + hdr_h + ph + pad
    p.fillRect(pad, fy, total_w - pad * 2, foot_h - 8, QColor("#050a07"))
    p.setPen(QColor("#52ffa8"))
    p.drawRect(pad, fy, total_w - pad * 2, foot_h - 8)
    p.setFont(QFont(mono, 8))
    for idx, line in enumerate(scorecard_lines):
        col = "#ff4545" if "FAIL" in line else ("#52ffa8" if "PASS" in line else "#d6ffea")
        p.setPen(QColor(col))
        p.drawText(pad + 10, fy + 18 + idx * 16, line)
    p.end()
    sheet.save(str(out_path))


def _probe_environment() -> dict:
    info: dict = {
        "DISPLAY": os.environ.get("DISPLAY", ""),
        "WAYLAND_DISPLAY": os.environ.get("WAYLAND_DISPLAY", ""),
        "XDG_SESSION_TYPE": os.environ.get("XDG_SESSION_TYPE", ""),
        "XDG_CURRENT_DESKTOP": os.environ.get("XDG_CURRENT_DESKTOP", ""),
        "QT_QPA_PLATFORM": os.environ.get("QT_QPA_PLATFORM", ""),
    }
    if not (IS_LINUX and os.environ.get("DISPLAY") and not is_wayland_platform() and os.environ.get("QT_QPA_PLATFORM", "") != "offscreen"):
        return info
    info["wm_check"] = _run_cmd(["xprop", "-root", "_NET_SUPPORTING_WM_CHECK"])
    info["kwin_dbus_compositing"] = (
        _run_cmd(["qdbus6", "org.kde.KWin", "/Compositor", "active"])
        or _run_cmd(["qdbus", "org.kde.KWin", "/Compositor", "active"])
    )
    tree = _run_cmd(["xwininfo", "-root", "-tree"])
    live_wins = []
    for line in tree.splitlines():
        if '"Rigbay"' not in line:
            continue
        tok = line.strip().split()[0]
        props = _run_cmd(["xprop", "-id", tok, "_NET_WM_WINDOW_TYPE", "_NET_WM_WINDOW_OPACITY", "_KDE_NET_WM_BLUR_BEHIND_REGION"])
        winfo = _run_cmd(["xwininfo", "-id", tok])
        depth_line = next((ln.strip() for ln in winfo.splitlines() if "Depth:" in ln), "")
        live_wins.append({"wid": tok, "depth": depth_line, "props": props})
    info["existing_live_rigbay_windows"] = live_wins
    return info


def _pump_events(app: QApplication, steps: int = 10, delay_s: float = 0.03) -> None:
    for _ in range(steps):
        app.processEvents()
        time.sleep(delay_s)


def _create_backdrop(app: QApplication, live: bool, tx: int, ty: int, tw: int, th: int, out_dir: Path) -> tuple[_CalibrationBackdrop | None, QImage]:
    backdrop_img = QImage(tw, th, QImage.Format.Format_ARGB32)
    bp = QPainter(backdrop_img)
    _paint_checkerboard(bp, tw, th)
    bp.end()
    if not live:
        return None, backdrop_img
    backdrop_win = _CalibrationBackdrop(tx, ty, tw, th)
    backdrop_win.show()
    backdrop_win.raise_()
    _pump_events(app)
    captured_bg = _capture_live_screen_region(tx, ty, tw, th, out_dir / "_tmp_bg.png")
    return backdrop_win, (captured_bg if captured_bg is not None else backdrop_img)


def _sync_live_backdrop(
    app: QApplication,
    backdrop_win: _CalibrationBackdrop | None,
    win: QWidget,
    backdrop_img: QImage,
    phys_rect: tuple[int, int, int, int],
    geom: tuple[int, int, int, int],
    out_dir: Path,
) -> QImage:
    if backdrop_win is None:
        return backdrop_img
    gx, gy, gw, gh = geom
    px, py, pw_phys, ph_phys = phys_rect
    backdrop_win.setGeometry(gx, gy, gw, gh)
    backdrop_win.show()
    backdrop_win.raise_()
    win.hide()
    _pump_events(app)
    captured_bg = grab_x11_root_region(px, py, pw_phys, ph_phys) or _capture_live_screen_region(
        px, py, pw_phys, ph_phys, out_dir / "_tmp_bg.png"
    )
    if captured_bg is not None:
        backdrop_img = captured_bg.scaled(gw, gh, Qt.AspectRatioMode.IgnoreAspectRatio, Qt.TransformationMode.SmoothTransformation)
    win.setGeometry(gx, gy, gw, gh)
    win.show()
    win.raise_()
    _pump_events(app)
    return backdrop_img


def _test_click_collapse(app: QApplication, win) -> bool:
    first_sec = next(iter(win._sections.values()))
    was_exp = first_sec.is_expanded
    QTest.mouseClick(first_sec._header, Qt.MouseButton.LeftButton, pos=QPoint(10, 12))
    app.processEvents()
    after_1 = first_sec.is_expanded
    QTest.mouseClick(first_sec._header, Qt.MouseButton.LeftButton, pos=QPoint(10, 12))
    app.processEvents()
    return (after_1 != was_exp) and (first_sec.is_expanded == was_exp)


def _evaluate_mode_capture(
    mode: str,
    internal_alpha: float,
    sim_img: QImage,
    live_img: QImage,
    capture_failed: bool,
    live: bool,
    diag: X11DiagInfo,
) -> tuple[float, float, QImage, bool, str]:
    if capture_failed:
        return 0.0, 255.0, live_img, False, "FAIL: live screen capture failed (no compositor/capture tool available)"
    bleed = _measure_checkerboard_bleed(live_img)
    mae, heat = _image_mae_and_heatmap(sim_img, live_img)
    if mode == "off":
        passed = internal_alpha >= 250.0 and bleed <= 2.0
        msg = (
            f"PASS: 100% solid opaque (alpha={internal_alpha:.0f}, bleed={bleed:.1f}%)"
            if passed
            else f"FAIL: expected solid opaque in off mode (alpha={internal_alpha:.0f}, bleed={bleed:.1f}%)"
        )
        return bleed, mae, heat, passed, msg
    passed = bleed >= 12.0
    if passed:
        return bleed, mae, heat, True, f"PASS: real backdrop bleed={bleed:.1f}% (MAE vs ref={mae})"
    if live and diag.is_x11 and not diag.compositor_active:
        return bleed, mae, heat, False, "INFO: X11 compositor is OFF — Glass/Window require KDE Compositor or Wayland (use Mode: Off for solid)"
    if live and diag.is_x11 and diag.window_depth != 32 and mode == "glass":
        return bleed, mae, heat, False, f"FAIL: X11 assigned {diag.window_depth}-bit opaque visual instead of 32-bit ARGB"
    return bleed, mae, heat, False, f"FAIL: backdrop bleed={bleed:.1f}% (<12% threshold); check compositor / KWin window rules"


def _grab_sim_and_live(
    win,
    backdrop_img: QImage,
    mode: str,
    opacity: float,
    live: bool,
    is_wl: bool,
    wid: int,
    gw: int,
    gh: int,
    phys_rect: tuple[int, int, int, int],
    out_dir: Path,
) -> tuple[float, QImage, QImage, bool]:
    qt_grab = win.grab().toImage().convertToFormat(QImage.Format.Format_ARGB32)
    qt_grab.setDevicePixelRatio(1.0)
    if qt_grab.width() != gw or qt_grab.height() != gh:
        qt_grab = qt_grab.scaled(gw, gh, Qt.AspectRatioMode.IgnoreAspectRatio, Qt.TransformationMode.SmoothTransformation)
        qt_grab.setDevicePixelRatio(1.0)
    internal_alpha = _measure_internal_bg_alpha(qt_grab)
    sim_img = _composite_reference(backdrop_img, qt_grab, opacity if mode == "window" else 1.0)
    if not live:
        return internal_alpha, sim_img, sim_img, False
    cpx, cpy, cpw, cph = (get_physical_window_rect(wid) if not is_wl else None) or phys_rect
    raw_live = grab_x11_root_region(cpx, cpy, cpw, cph) or _capture_live_screen_region(
        cpx, cpy, cpw, cph, out_dir / f"_tmp_live_{mode}.png"
    )
    if raw_live is not None:
        return internal_alpha, sim_img, raw_live.scaled(gw, gh, Qt.AspectRatioMode.IgnoreAspectRatio, Qt.TransformationMode.SmoothTransformation), False
    err_img = QImage(gw, gh, QImage.Format.Format_ARGB32)
    err_img.fill(QColor(32, 0, 0, 255))
    return internal_alpha, sim_img, err_img, True


def _verify_single_mode(
    app: QApplication,
    win,
    backdrop_win: _CalibrationBackdrop | None,
    backdrop_img: QImage,
    mode: str,
    opacity: float,
    live: bool,
    is_wl: bool,
    geom: tuple[int, int, int, int],
    phys_rect: tuple[int, int, int, int],
    out_dir: Path,
) -> tuple[ModeResult, QImage, QImage, QImage, bool]:
    gx, gy, gw, gh = geom
    win.set_opacity_mode(mode)
    win.set_opacity(1.0 if mode == "off" else opacity)
    if backdrop_win is not None:
        backdrop_win.setGeometry(gx, gy, gw, gh)
        backdrop_win.raise_()
    win.setGeometry(gx, gy, gw, gh)
    win.raise_()
    _pump_events(app, steps=10, delay_s=0.025)

    wid = 0 if is_wl else int(win.winId())
    diag: X11DiagInfo = inspect_x11_window(wid)
    internal_alpha, sim_img, live_img, capture_failed = _grab_sim_and_live(
        win, backdrop_img, mode, opacity, live, is_wl, wid, gw, gh, phys_rect, out_dir
    )
    bleed, mae, heat, passed, reason = _evaluate_mode_capture(
        mode, internal_alpha, sim_img, live_img, capture_failed, live, diag
    )
    res = ModeResult(
        mode=mode,
        opacity_requested=1.0 if mode == "off" else opacity,
        internal_alpha_avg=internal_alpha,
        live_bleed_pct=bleed,
        sim_vs_live_mae=mae,
        x11_depth=diag.window_depth,
        x11_compositor_active=diag.compositor_active,
        x11_opacity_atom_pct=diag.opacity_atom_pct,
        passed=passed,
        diagnosis=reason,
    )
    return res, sim_img, live_img, heat, capture_failed


def _format_scorecard(live: bool, env_info: dict, click_collapse_ok: bool, results: list[ModeResult]) -> list[str]:
    mode_tag = "LIVE" if live else "OFFLINE"
    disp = env_info["DISPLAY"] or "none"
    de = env_info["XDG_CURRENT_DESKTOP"] or "none"
    cc_tag = "PASS" if click_collapse_ok else "FAIL"
    lines = [f"SESSION: {mode_tag} | QPA={active_qt_platform()} | DISPLAY={disp} | DE={de} | CLICK-COLLAPSE: {cc_tag}"]
    for r in results:
        cm_tag = "ON" if r.x11_compositor_active else "OFF"
        lines.append(
            f"MODE={r.mode:<6} | alpha={r.internal_alpha_avg:5.1f} | bleed={r.live_bleed_pct:5.1f}% | "
            f"MAE={r.sim_vs_live_mae:5.1f} | depth={r.x11_depth}b | cm={cm_tag} | {r.diagnosis}"
        )
    return lines


def _emit_verify_outputs(
    out_dir: Path,
    live: bool,
    env_info: dict,
    click_collapse_ok: bool,
    any_capture_failed: bool,
    results: list[ModeResult],
    sheet_panels: list[tuple[str, QImage]],
    xprop_dump: str,
    is_x11_live: bool,
) -> int:
    scorecard = _format_scorecard(live, env_info, click_collapse_ok, results)
    sheet_path = out_dir / ("verify_live_compare.png" if live else "verify_offline_compare.png")
    _build_comparison_sheet(sheet_panels, scorecard, sheet_path)

    report = {
        "mode": "live" if live else "offline",
        "environment": env_info,
        "click_collapse_passed": click_collapse_ok,
        "capture_failed": any_capture_failed,
        "results": [asdict(r) for r in results],
        "xprop_test_window": xprop_dump,
        "comparison_sheet": str(sheet_path),
    }
    report_path = out_dir / ("verify_live_report.json" if live else "verify_offline_report.json")
    report_path.write_text(json.dumps(report, indent=2) + "\n", encoding="utf-8")

    print("=" * 78)
    print(f"RIGBAY VERIFY ({'LIVE DESKTOP' if live else 'OFFLINE HEADLESS'})")
    print("=" * 78)
    for line in scorecard:
        print(" ", line)
    print("-" * 78)
    print(f"Report JSON:      {report_path}")
    print(f"Comparison Sheet: {sheet_path}")
    print("=" * 78)

    expected = [r for r in results if not (live and is_x11_live and not r.x11_compositor_active and r.mode != "off")]
    all_ok = click_collapse_ok and not any_capture_failed and bool(expected) and all(r.passed for r in expected)
    return 0 if all_ok else 2


def _init_verify_window(app: QApplication, tx: int, ty: int, tw: int, th: int, opacity: float):
    from ..ui.main_window import RigbayWindow

    cfg = RigbayConfig(
        x=tx, y=ty, width=tw, height=th, show_tray=False, kwin_blur=False, auto_fit=False,
        boot_animation=False, design="romulus", palette="romulus-crt", opacity=opacity,
        opacity_mode="glass", window_mode="top", _ephemeral=True,
    )
    win = RigbayWindow(cfg)
    win.setGeometry(tx, ty, tw, th)
    win.show()
    win.raise_()
    for _ in range(12):
        win.tick()
        win.step_animations_once(0.04)
        _pump_events(app, steps=1, delay_s=0.03)
    return win


def _run_verify_modes(
    app: QApplication,
    win,
    backdrop_win: _CalibrationBackdrop | None,
    backdrop_img: QImage,
    opacity: float,
    live: bool,
    is_wl: bool,
    geom: tuple[int, int, int, int],
    phys_rect: tuple[int, int, int, int],
    out_dir: Path,
) -> tuple[list[ModeResult], list[tuple[str, QImage]], bool]:
    results: list[ModeResult] = []
    sheet_panels: list[tuple[str, QImage]] = []
    primary_saved = False
    any_capture_failed = False

    for mode in ("off", "glass", "window"):
        res, sim_img, live_img, heat, cap_fail = _verify_single_mode(
            app, win, backdrop_win, backdrop_img, mode, opacity, live, is_wl, geom, phys_rect, out_dir
        )
        any_capture_failed = any_capture_failed or cap_fail
        results.append(res)
        if not primary_saved or (mode == "glass" and res.passed):
            primary_saved = True
            sim_img.save(str(out_dir / ("live_reference.png" if live else "offline_reference.png")))
            live_img.save(str(out_dir / ("live_capture.png" if live else "offline_capture.png")))
            lbl3 = "3. LIVE CAPTURE FAILED" if cap_fail else (f"3. ACTUAL LIVE ({mode.upper()})" if live else "3. OFFLINE COMPOSITE")
            sheet_panels = [
                ("1. CALIBRATION BACKDROP", backdrop_img),
                ("2. SIMULATED REFERENCE (QT)", sim_img),
                (lbl3, live_img),
                (f"4. DIFF x3 (MAE={res.sim_vs_live_mae})", heat),
            ]
    return results, sheet_panels, any_capture_failed


def run_verify(live: bool, out_dir: Path, opacity: float = 0.55) -> int:
    out_dir.mkdir(parents=True, exist_ok=True)
    if not live:
        os.environ["QT_QPA_PLATFORM"] = "offscreen"

    fmt = QSurfaceFormat.defaultFormat()
    fmt.setAlphaBufferSize(8)
    QSurfaceFormat.setDefaultFormat(fmt)
    app = QApplication.instance() or QApplication([sys.argv[0]])
    app.setStyle("Fusion")

    env_info = _probe_environment()
    tw, th = 472, 540
    scr = app.primaryScreen()
    tx, ty = ((scr.availableGeometry().left() + 120, scr.availableGeometry().top() + 120) if (live and scr is not None) else (120, 120))
    backdrop_win, backdrop_img = _create_backdrop(app, live, tx, ty, tw, th, out_dir)
    win = _init_verify_window(app, tx, ty, tw, th, opacity)

    is_wl = live and is_wayland_platform()
    is_x11_live = live and IS_LINUX and not is_wl
    fg = win.frameGeometry()
    geom = (fg.x(), fg.y(), fg.width(), fg.height())
    phys_rect = (get_physical_window_rect(int(win.winId())) if is_x11_live else None) or geom
    if live:
        backdrop_img = _sync_live_backdrop(app, backdrop_win, win, backdrop_img, phys_rect, geom, out_dir)

    click_collapse_ok = _test_click_collapse(app, win)
    results, sheet_panels, any_capture_failed = _run_verify_modes(
        app, win, backdrop_win, backdrop_img, opacity, live, is_wl, geom, phys_rect, out_dir
    )

    xprop_dump = _run_cmd(["xprop", "-id", str(int(win.winId()))]) if is_x11_live else ""
    win.close()
    if backdrop_win is not None:
        backdrop_win.close()
    app.processEvents()
    for tmp in out_dir.glob("_tmp_*.png"):
        tmp.unlink(missing_ok=True)

    return _emit_verify_outputs(
        out_dir, live, env_info, click_collapse_ok, any_capture_failed, results, sheet_panels, xprop_dump, is_x11_live
    )


def run_compare(ref_path: Path, live_path: Path, out_path: Path) -> int:
    os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
    app = QApplication.instance() or QApplication([sys.argv[0]])
    _ = app

    img_ref = QImage(str(ref_path))
    img_live = QImage(str(live_path))
    if img_ref.isNull():
        print(f"Error: cannot read reference image: {ref_path}", file=sys.stderr)
        return 1
    if img_live.isNull():
        print(f"Error: cannot read live image: {live_path}", file=sys.stderr)
        return 1

    mae, heat = _image_mae_and_heatmap(img_ref, img_live)
    out_path.parent.mkdir(parents=True, exist_ok=True)
    scorecard = [
        f"REFERENCE: {ref_path.name} ({img_ref.width()}x{img_ref.height()})",
        f"LIVE:      {live_path.name} ({img_live.width()}x{img_live.height()})",
        f"MEAN ABSOLUTE RGB ERROR (MAE): {mae:.2f} / 255.0  ({'CLOSE MATCH' if mae < 22 else 'SIGNIFICANT VISUAL DRIFT'})",
    ]
    _build_comparison_sheet(
        [("1. REFERENCE", img_ref), ("2. LIVE CAPTURE", img_live), (f"3. DIFF x3 (MAE={mae})", heat)],
        scorecard,
        out_path,
    )
    print("\n".join(scorecard))
    print(f"Saved diff sheet: {out_path}")
    return 0


def main(argv: list[str] | None = None) -> int:
    p = argparse.ArgumentParser(
        prog="rigbay-verify",
        description="Test Rigbay transparency & interactions against live screen pixels and compare builds.",
    )
    g = p.add_mutually_exclusive_group(required=True)
    g.add_argument("--live", action="store_true", help="Run live desktop pixel-truth transparency & click test")
    g.add_argument("--offline", action="store_true", help="Run headless offline reference verification")
    g.add_argument("--compare", nargs=2, metavar=("REF_PNG", "LIVE_PNG"), help="Diff any reference PNG vs live PNG")
    p.add_argument(
        "--out",
        default=str(Path.home() / ".cache" / "rigbay" / "verify"),
        help="Output directory (or PNG path for --compare)",
    )
    p.add_argument("--opacity", type=float, default=0.55, help="Test opacity level (default 0.55)")
    args = p.parse_args(argv)

    if args.compare:
        out_p = Path(args.out)
        if out_p.suffix.lower() != ".png":
            out_p = out_p / "compare_diff.png"
        return run_compare(Path(args.compare[0]), Path(args.compare[1]), out_p)

    return run_verify(live=args.live, out_dir=Path(args.out), opacity=args.opacity)


if __name__ == "__main__":
    raise SystemExit(main())
