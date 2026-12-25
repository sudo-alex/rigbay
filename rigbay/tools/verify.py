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
from dataclasses import asdict, dataclass
import json
import os
from pathlib import Path
import shutil
import subprocess
import sys
import time

from PyQt6.QtCore import QPoint, QRect, Qt
from PyQt6.QtGui import QColor, QFont, QImage, QPainter, QSurfaceFormat
from PyQt6.QtTest import QTest
from PyQt6.QtWidgets import QApplication, QWidget

from ..config import RigbayConfig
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


def _capture_live_screen_region(x: int, y: int, w: int, h: int, tmp_png: Path) -> QImage | None:
    """
    Capture ACTUAL composited pixels visible on the monitor at (x, y, w, h).
    Prefers ImageMagick `import -window root` (reads real X11 composite output),
    then `scrot`, then Qt `QScreen.grabWindow(0)`.
    """
    if is_wayland_platform():
        if shutil.which("spectacle"):
            try:
                rc = subprocess.run(
                    ["spectacle", "-b", "-n", "-f", "-o", str(tmp_png)],
                    capture_output=True,
                    timeout=5,
                    check=False,
                )
                if rc.returncode == 0 and tmp_png.exists():
                    full = QImage(str(tmp_png))
                    if not full.isNull():
                        cropped = full.copy(x, y, w, h)
                        if not cropped.isNull():
                            return cropped.convertToFormat(QImage.Format.Format_ARGB32)
            except (OSError, subprocess.TimeoutExpired):
                pass
        return None

    if shutil.which("import"):
        try:
            rc = subprocess.run(
                ["import", "-window", "root", "-crop", f"{w}x{h}+{x}+{y}", str(tmp_png)],
                capture_output=True,
                timeout=5,
                check=False,
            )
            if rc.returncode == 0 and tmp_png.exists():
                img = QImage(str(tmp_png))
                if not img.isNull():
                    return img.convertToFormat(QImage.Format.Format_ARGB32)
        except (OSError, subprocess.TimeoutExpired):
            pass

    if shutil.which("scrot"):
        try:
            rc = subprocess.run(
                ["scrot", "-a", f"{x},{y},{w},{h}", "-o", str(tmp_png)],
                capture_output=True,
                timeout=5,
                check=False,
            )
            if rc.returncode == 0 and tmp_png.exists():
                img = QImage(str(tmp_png))
                if not img.isNull():
                    return img.convertToFormat(QImage.Format.Format_ARGB32)
        except (OSError, subprocess.TimeoutExpired):
            pass

    scr = QApplication.primaryScreen()
    if scr is not None:
        pm = scr.grabWindow(0, x, y, w, h)
        if not pm.isNull():
            return pm.toImage().convertToFormat(QImage.Format.Format_ARGB32)
    return None


def _argb_memory(img: QImage) -> tuple[QImage, memoryview, int]:
    argb = img if img.format() == QImage.Format.Format_ARGB32 else img.convertToFormat(QImage.Format.Format_ARGB32)
    ptr = argb.constBits()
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
        for tx, r_val, g_val in zip(tile_x, r_vals, g_vals):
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
    if sys.platform.startswith("linux") and os.environ.get("DISPLAY") and not is_wayland_platform() and os.environ.get("QT_QPA_PLATFORM", "") != "offscreen":
        info["wm_check"] = _run_cmd(["xprop", "-root", "_NET_SUPPORTING_WM_CHECK"])
        info["kwin_dbus_compositing"] = (
            _run_cmd(["qdbus6", "org.kde.KWin", "/Compositor", "active"])
            or _run_cmd(["qdbus", "org.kde.KWin", "/Compositor", "active"])
        )
        # Find any already-running live Rigbay windows
        tree = _run_cmd(["xwininfo", "-root", "-tree"])
        live_wins = []
        for line in tree.splitlines():
            if '"Rigbay"' in line:
                tok = line.strip().split()[0]
                props = _run_cmd(["xprop", "-id", tok, "_NET_WM_WINDOW_TYPE", "_NET_WM_WINDOW_OPACITY", "_KDE_NET_WM_BLUR_BEHIND_REGION"])
                winfo = _run_cmd(["xwininfo", "-id", tok])
                depth_line = next((l.strip() for l in winfo.splitlines() if "Depth:" in l), "")
                live_wins.append({"wid": tok, "depth": depth_line, "props": props})
        info["existing_live_rigbay_windows"] = live_wins
    return info


def run_verify(live: bool, out_dir: Path, opacity: float = 0.55) -> int:
    out_dir.mkdir(parents=True, exist_ok=True)
    if not live:
        os.environ["QT_QPA_PLATFORM"] = "offscreen"

    fmt = QSurfaceFormat.defaultFormat()
    fmt.setAlphaBufferSize(8)
    QSurfaceFormat.setDefaultFormat(fmt)

    app = QApplication.instance() or QApplication([sys.argv[0]])
    app.setStyle("Fusion")

    from ..ui.main_window import RigbayWindow

    env_info = _probe_environment()
    tw, th = 472, 540
    scr = app.primaryScreen()
    if live and scr is not None:
        sgeo = scr.availableGeometry()
        tx = sgeo.left() + 120
        ty = sgeo.top() + 120
    else:
        tx, ty = 120, 120

    # Prepare backdrop (real window in --live, synthetic QImage in --offline)
    backdrop_win: _CalibrationBackdrop | None = None
    backdrop_img = QImage(tw, th, QImage.Format.Format_ARGB32)
    bp = QPainter(backdrop_img)
    _paint_checkerboard(bp, tw, th)
    bp.end()

    if live:
        backdrop_win = _CalibrationBackdrop(tx, ty, tw, th)
        backdrop_win.show()
        backdrop_win.raise_()
        for _ in range(10):
            app.processEvents()
            time.sleep(0.03)
        captured_bg = _capture_live_screen_region(tx, ty, tw, th, out_dir / "_tmp_bg.png")
        if captured_bg is not None:
            backdrop_img = captured_bg

    cfg = RigbayConfig(
        x=tx,
        y=ty,
        width=tw,
        height=th,
        show_tray=False,
        kwin_blur=False,
        auto_fit=False,
        boot_animation=False,
        design="romulus",
        palette="romulus-crt",
        opacity=opacity,
        opacity_mode="glass",
        window_mode="top",
        _ephemeral=True,
    )
    win = RigbayWindow(cfg)
    win.setGeometry(tx, ty, tw, th)
    win.show()
    win.raise_()
    for _ in range(12):
        win.tick()
        win.step_animations_once(0.04)
        app.processEvents()
        time.sleep(0.03)

    # Sync calibration backdrop directly behind Rigbay at its EXACT physical X11 rect!
    is_wl = live and is_wayland_platform()
    is_x11_live = live and sys.platform.startswith("linux") and not is_wl
    fg = win.frameGeometry()
    gx, gy, gw, gh = fg.x(), fg.y(), fg.width(), fg.height()
    phys = get_physical_window_rect(int(win.winId())) if is_x11_live else None
    px, py, pw_phys, ph_phys = phys if phys else (gx, gy, gw, gh)

    if live and backdrop_win is not None:
        backdrop_win.setGeometry(gx, gy, gw, gh)
        backdrop_win.show()
        backdrop_win.raise_()
        win.hide()
        for _ in range(10):
            app.processEvents()
            time.sleep(0.03)
        captured_bg = grab_x11_root_region(px, py, pw_phys, ph_phys) or _capture_live_screen_region(
            px, py, pw_phys, ph_phys, out_dir / "_tmp_bg.png"
        )
        if captured_bg is not None:
            backdrop_img = captured_bg.scaled(gw, gh, Qt.AspectRatioMode.IgnoreAspectRatio, Qt.TransformationMode.SmoothTransformation)
        win.setGeometry(gx, gy, gw, gh)
        win.show()
        win.raise_()
        for _ in range(10):
            app.processEvents()
            time.sleep(0.03)

    # Test real click-to-collapse while live!
    click_collapse_ok = False
    first_sec = next(iter(win._sections.values()))
    was_exp = first_sec.is_expanded
    QTest.mouseClick(first_sec._header, Qt.MouseButton.LeftButton, pos=QPoint(10, 12))
    app.processEvents()
    after_1 = first_sec.is_expanded
    QTest.mouseClick(first_sec._header, Qt.MouseButton.LeftButton, pos=QPoint(10, 12))
    app.processEvents()
    after_2 = first_sec.is_expanded
    click_collapse_ok = (after_1 != was_exp) and (after_2 == was_exp)

    # Test all 3 clean transparency modes: off (100% solid), glass, window
    modes = ["off", "glass", "window"]
    results: list[ModeResult] = []
    sheet_panels: list[tuple[str, QImage]] = []
    primary_saved = False
    any_capture_failed = False

    for mode in modes:
        win.set_opacity_mode(mode)
        win.set_opacity(1.0 if mode == "off" else opacity)
        if backdrop_win is not None:
            backdrop_win.setGeometry(gx, gy, gw, gh)
            backdrop_win.raise_()
        win.setGeometry(gx, gy, gw, gh)
        win.raise_()
        for _ in range(10):
            app.processEvents()
            time.sleep(0.025)

        wid = 0 if is_wl else int(win.winId())
        diag: X11DiagInfo = inspect_x11_window(wid)
        cur_phys = get_physical_window_rect(wid) if (live and not is_wl) else None
        cpx, cpy, cpw, cph = cur_phys if cur_phys else (px, py, pw_phys, ph_phys)

        qt_grab = win.grab().toImage().convertToFormat(QImage.Format.Format_ARGB32)
        qt_grab.setDevicePixelRatio(1.0)
        if qt_grab.width() != gw or qt_grab.height() != gh:
            qt_grab = qt_grab.scaled(gw, gh, Qt.AspectRatioMode.IgnoreAspectRatio, Qt.TransformationMode.SmoothTransformation)
            qt_grab.setDevicePixelRatio(1.0)
        internal_alpha = _measure_internal_bg_alpha(qt_grab)

        win_op_expected = opacity if mode == "window" else 1.0
        sim_img = _composite_reference(backdrop_img, qt_grab, win_op_expected)

        capture_failed = False
        if live:
            raw_live = grab_x11_root_region(cpx, cpy, cpw, cph) or _capture_live_screen_region(
                cpx, cpy, cpw, cph, out_dir / f"_tmp_live_{mode}.png"
            )
            if raw_live is not None:
                live_img = raw_live.scaled(gw, gh, Qt.AspectRatioMode.IgnoreAspectRatio, Qt.TransformationMode.SmoothTransformation)
            else:
                capture_failed = True
                any_capture_failed = True
                live_img = QImage(gw, gh, QImage.Format.Format_ARGB32)
                live_img.fill(QColor(32, 0, 0, 255))
        else:
            live_img = sim_img

        if capture_failed:
            bleed = 0.0
            mae = 255.0
            heat = live_img
            passed = False
            reason = "FAIL: live screen capture failed (no compositor/capture tool available)"
        else:
            bleed = _measure_checkerboard_bleed(live_img)
            mae, heat = _image_mae_and_heatmap(sim_img, live_img)

            if mode == "off":
                passed = internal_alpha >= 250.0 and bleed <= 2.0
                reason = (
                    f"PASS: 100% solid opaque (alpha={internal_alpha:.0f}, bleed={bleed:.1f}%)"
                    if passed
                    else f"FAIL: expected solid opaque in off mode (alpha={internal_alpha:.0f}, bleed={bleed:.1f}%)"
                )
            else:
                passed = bleed >= 12.0
                if passed:
                    reason = f"PASS: real backdrop bleed={bleed:.1f}% (MAE vs ref={mae})"
                elif live and diag.is_x11 and not diag.compositor_active:
                    reason = "INFO: X11 compositor is OFF — Glass/Window require KDE Compositor or Wayland (use Mode: Off for solid)"
                elif live and diag.is_x11 and diag.window_depth != 32 and mode == "glass":
                    reason = f"FAIL: X11 assigned {diag.window_depth}-bit opaque visual instead of 32-bit ARGB"
                else:
                    reason = f"FAIL: backdrop bleed={bleed:.1f}% (<12% threshold); check compositor / KWin window rules"

        results.append(
            ModeResult(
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
        )

        if not primary_saved or (mode == "glass" and passed):
            primary_saved = True
            sim_img.save(str(out_dir / ("live_reference.png" if live else "offline_reference.png")))
            live_img.save(str(out_dir / ("live_capture.png" if live else "offline_capture.png")))
            sheet_panels = [
                ("1. CALIBRATION BACKDROP", backdrop_img),
                ("2. SIMULATED REFERENCE (QT)", sim_img),
                (
                    "3. LIVE CAPTURE FAILED" if capture_failed else (f"3. ACTUAL LIVE ({mode.upper()})" if live else "3. OFFLINE COMPOSITE"),
                    live_img,
                ),
                (f"4. DIFF x3 (MAE={mae})", heat),
            ]

    # Extra xprop capture of test window in live X11 mode
    xprop_dump = ""
    if is_x11_live:
        xprop_dump = _run_cmd(["xprop", "-id", str(int(win.winId()))])

    win.close()
    if backdrop_win is not None:
        backdrop_win.close()
    app.processEvents()

    # Clean temp captures
    for tmp in out_dir.glob("_tmp_*.png"):
        tmp.unlink(missing_ok=True)

    scorecard = [
        f"SESSION: {'LIVE' if live else 'OFFLINE'} | QPA={active_qt_platform()} | DISPLAY={env_info['DISPLAY'] or 'none'} | DE={env_info['XDG_CURRENT_DESKTOP'] or 'none'} | CLICK-COLLAPSE: {'PASS' if click_collapse_ok else 'FAIL'}",
    ]
    for r in results:
        scorecard.append(
            f"MODE={r.mode:<6} | alpha={r.internal_alpha_avg:5.1f} | bleed={r.live_bleed_pct:5.1f}% | "
            f"MAE={r.sim_vs_live_mae:5.1f} | depth={r.x11_depth}b | cm={'ON' if r.x11_compositor_active else 'OFF'} | {r.diagnosis}"
        )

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

    # Print crisp human-readable summary
    print("=" * 78)
    print(f"RIGBAY VERIFY ({'LIVE DESKTOP' if live else 'OFFLINE HEADLESS'})")
    print("=" * 78)
    for line in scorecard:
        print(" ", line)
    print("-" * 78)
    print(f"Report JSON:      {report_path}")
    print(f"Comparison Sheet: {sheet_path}")
    print("=" * 78)

    expected_results = [
        r for r in results
        if not (live and is_x11_live and not r.x11_compositor_active and r.mode != "off")
    ]
    all_ok = click_collapse_ok and not any_capture_failed and bool(expected_results) and all(r.passed for r in expected_results)
    return 0 if all_ok else 2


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
