"""Unit tests for extracted UI helper modules and hot-path rendering/collector optimizations."""

from __future__ import annotations

import os
import tempfile
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import MagicMock

from PyQt6.QtGui import QImage, QPainter
from PyQt6.QtWidgets import QApplication

from rigbay.collectors import (
    CpuMetrics,
    DccAppStatus,
    DiskIoMetrics,
    GpuMetrics,
    GpuProcess,
    LlmMetrics,
    MemoryMetrics,
    ProcessDccSnapshot,
    StorageSnapshot,
    SystemSnapshot,
)
from rigbay.collectors.system import _read_int_fast, _sample_even_subset
from rigbay.config import RigbayConfig
from rigbay.theme import DESIGN_ORDER, PALETTE_ORDER, get_design, get_theme
from rigbay.ui.charts import HtopCoreMatrix, PhosphorBar
from rigbay.ui.palette_commands import build_palette_commands, execute_palette_command
from rigbay.ui.window_profiles import apply_profile_opacity, handle_auto_profile
from rigbay.ui.window_telemetry import (
    evaluate_cautions,
    format_tray_tooltip,
    format_uptime,
    pick_llm_gpu_index,
)
from rigbay.ui.window_transparency import (
    format_transparency_diag,
    is_solid_mode,
    shell_alpha,
    sync_windows_transparency,
    sync_x11_transparency,
    transparency_advice,
)
from rigbay.x11_effects import X11DiagInfo


class TestExtractedWindowHelpers(unittest.TestCase):
    @classmethod
    def setUpClass(cls) -> None:
        os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
        cls._app = QApplication.instance() or QApplication(["rigbay-helpers-test"])

    def test_palette_commands_build_and_dispatch(self) -> None:
        win = MagicMock()
        win._cfg = RigbayConfig()
        win.all_profiles.return_value = {"LLM OPS": {"description": "LLM view"}}
        win._all_views.return_value = {"FULL": {}, "MINI": {}}

        cmds_linux = build_palette_commands(win, is_windows=False)
        ids_linux = {c[0] for c in cmds_linux}
        for did in DESIGN_ORDER:
            self.assertIn(f"design:{did}", ids_linux)
        for pid in PALETTE_ORDER:
            self.assertIn(f"palette:{pid}", ids_linux)
        self.assertIn("profile:LLM OPS", ids_linux)
        self.assertIn("view:MINI", ids_linux)
        self.assertNotIn("act:win_lhm", ids_linux)

        cmds_win = build_palette_commands(win, is_windows=True)
        self.assertIn("act:win_lhm", {c[0] for c in cmds_win})

        execute_palette_command(win, "act:cpu_heat")
        win._select_cpu_view.assert_called_once_with("heat")
        execute_palette_command(win, "act:snap_bl")
        win.snap_to_corner.assert_called_once_with("bl")
        execute_palette_command(win, "design:lcars")
        win.set_design.assert_called_once_with("lcars")
        execute_palette_command(win, "opacity:75")
        win.set_opacity.assert_called_once_with(0.75)
        execute_palette_command(win, "unknown:noop")

    def test_window_transparency_modes_advice_and_caching(self) -> None:
        cfg_off = RigbayConfig(opacity=0.7, opacity_mode="off")
        self.assertTrue(is_solid_mode(cfg_off))
        self.assertEqual(shell_alpha(cfg_off), 1.0)

        cfg_win = RigbayConfig(opacity=0.7, opacity_mode="window")
        self.assertFalse(is_solid_mode(cfg_win))
        self.assertEqual(shell_alpha(cfg_win), 0.96)

        cfg_glass = RigbayConfig(opacity=0.8, opacity_mode="glass")
        self.assertAlmostEqual(shell_alpha(cfg_glass), 0.08 + 0.8 * 0.87, places=4)

        rec, _banner, tag = transparency_advice(
            cfg_glass, None, is_windows=False, is_macos=False, is_wayland=True
        )
        self.assertEqual((rec, tag), ("glass", " · WAYLAND"))

        x11_off = X11DiagInfo(
            is_x11=True,
            display=":0",
            compositor_active=False,
            compositor_owner_id=0,
            window_depth=24,
            opacity_atom_pct=None,
            root_pixmap_id=0,
            note="no cm",
        )
        rec_x, banner_x, tag_x = transparency_advice(
            cfg_glass, x11_off, is_windows=False, is_macos=False, is_wayland=False
        )
        self.assertEqual((rec_x, tag_x), ("off", " · NO COMPOSITOR"))
        self.assertIn("Compositor OFF", banner_x)

        diag_win = format_transparency_diag(
            cfg_glass, "windows", None, 1.0, is_windows=True, is_macos=False, is_wayland=False
        )
        self.assertIn("Native Windows DWM", diag_win)

        fake_win = SimpleNamespace(
            _x11_applied_op=None,
            _x11_applied_blur=None,
            _dwm_applied_blur=None,
            width=lambda: 400,
            height=lambda: 700,
        )
        op_fn, blur_fn, dwm_fn = MagicMock(), MagicMock(), MagicMock()
        sync_x11_transparency(fake_win, 0, 0.8, True, set_opacity_fn=op_fn, set_blur_fn=blur_fn)
        op_fn.assert_not_called()
        sync_x11_transparency(fake_win, 123, 0.8, True, set_opacity_fn=op_fn, set_blur_fn=blur_fn)
        sync_x11_transparency(fake_win, 123, 0.8, True, set_opacity_fn=op_fn, set_blur_fn=blur_fn)
        op_fn.assert_called_once_with(123, 0.8)
        blur_fn.assert_called_once_with(123, True, 400, 700)

        sync_windows_transparency(fake_win, 456, True, set_blur_fn=dwm_fn)
        sync_windows_transparency(fake_win, 456, True, set_blur_fn=dwm_fn)
        dwm_fn.assert_called_once_with(456, True)

    def test_window_telemetry_helpers(self) -> None:
        self.assertEqual(format_uptime(3660), "UP 1h01m")
        self.assertEqual(format_uptime(90060), "UP 1d01h")

        g0 = GpuMetrics(
            index=0, name="GPU0", short_name="GPU0", util_gpu_pct=40.0,
            vram_used_mib=4000, vram_total_mib=16000, temp_c=60.0,
        )
        g1 = GpuMetrics(
            index=1, name="GPU1", short_name="GPU1", util_gpu_pct=85.0,
            vram_used_mib=15500, vram_total_mib=16000, temp_c=88.0,
            processes=[GpuProcess(pid=42, name="vllm", vram_mib=14000, tag="LLM")],
        )
        llm_on = LlmMetrics(active=True, tok_per_s=42.5)
        self.assertEqual(pick_llm_gpu_index([g0, g1], None), -1)
        self.assertEqual(pick_llm_gpu_index([g0, g1], llm_on), 1)

        cpu = CpuMetrics("TestCPU", 50.0, [50.0], 3.8, 4.5, 90.0, None, 1.0, 1.0, 1.0, 1, 1)
        mem = MemoryMetrics(
            total_gib=32.0, used_app_gib=30.5, available_gib=1.5, free_strict_gib=1.0,
            cached_gib=0.5, shared_gib=0.0, swap_total_gib=0.0, swap_used_gib=0.0, swap_free_gib=0.0,
        )
        sys_snap = SystemSnapshot("ws", "6.12", 120.0, cpu, mem)
        sto_snap = StorageSnapshot(disks=[DiskIoMetrics("nvme0n1", "SSD", 1000.0, temp_c=75.0)])
        proc_snap = ProcessDccSnapshot(
            active_dccs=[DccAppStatus(app="Houdini", role="3D", pid=7, cpu_pct=50.0, ram_gib=12.0)]
        )

        alerts, target, keys = evaluate_cautions(
            [g0, g1], sys_snap, sto_snap, RigbayConfig().thresholds(), proc_snap
        )
        self.assertEqual(target, "gpu:1")
        self.assertIn("gpu_temp:1", keys)
        self.assertIn("gpu_vram:1", keys)
        self.assertIn("cpu_temp", keys)
        self.assertIn("ram_low", keys)
        self.assertIn("nvme_temp:nvme0n1", keys)
        self.assertTrue(any("HOUDINI OOM:" in a for a in alerts))

        tip = format_tray_tooltip([g0, g1], sys_snap, llm_on, alerts)
        self.assertIn("⚠ Rigbay", tip)
        self.assertIn("42.5 tok/s", tip)

    def test_window_profiles_opacity_and_auto_hysteresis(self) -> None:
        cfg = RigbayConfig(opacity=0.8, opacity_mode="glass")
        apply_profile_opacity(cfg, {"opacity_mode": "solid", "opacity": 0.5})
        self.assertEqual((cfg.opacity_mode, cfg.opacity), ("off", 1.0))

        apply_profile_opacity(cfg, {"opacity_mode": "auto", "opacity": 0.65})
        self.assertEqual((cfg.opacity_mode, cfg.opacity), ("glass", 0.65))

        apply_profile_opacity(cfg, {"opacity": float("nan")})
        self.assertEqual(cfg.opacity, 0.65)
        apply_profile_opacity(cfg, {"opacity": True})
        self.assertEqual(cfg.opacity, 0.65)

        fake_win = MagicMock()
        fake_win._cfg = RigbayConfig(auto_profile=True, auto_profile_llm="LLM OPS")
        fake_win._sections = {}
        fake_win._auto_profile_paused = False
        fake_win._auto_active_workload = "IDLE"
        fake_win._auto_pending_workload = "IDLE"
        fake_win._auto_pending_ticks = 0
        fake_win._auto_saved_baseline = None
        fake_win.apply_profile.return_value = True

        # 1st LLM tick should wait for hysteresis; 2nd engages LLM OPS
        handle_auto_profile(fake_win, "LLM")
        fake_win.apply_profile.assert_not_called()
        handle_auto_profile(fake_win, "LLM")
        fake_win.apply_profile.assert_called_once_with("LLM OPS", animate=False, persist=False)
        self.assertIsNotNone(fake_win._auto_saved_baseline)

        # Paused auto-profile ignores workload changes
        fake_win._auto_profile_paused = True
        for _ in range(8):
            handle_auto_profile(fake_win, "IDLE")
        self.assertEqual(fake_win._auto_active_workload, "LLM")

    def test_cpufreq_sampling_and_batched_chart_rendering(self) -> None:
        paths_128 = [f"/sys/devices/system/cpu/cpu{i}/cpufreq/scaling_cur_freq" for i in range(128)]
        sub = _sample_even_subset(paths_128, limit=16)
        self.assertEqual(len(sub), 16)
        self.assertEqual(sub[0], paths_128[0])
        self.assertEqual(_sample_even_subset(paths_128[:8], limit=16), paths_128[:8])

        with tempfile.TemporaryDirectory() as td:
            p_ok = Path(td) / "freq"
            p_bad = Path(td) / "bad"
            p_ok.write_text("4200000\n", encoding="utf-8")
            p_bad.write_text("n/a\n", encoding="utf-8")
            self.assertEqual(_read_int_fast(str(p_ok)), 4200000)
            self.assertIsNone(_read_int_fast(str(p_bad)))
            self.assertIsNone(_read_int_fast(str(Path(td) / "missing")))

        pal = get_theme("romulus-crt", "", "romulus")
        # Exercise batched PhosphorBar rendering across blocks & led_pills at edge values
        bar = PhosphorBar(pal)
        bar.resize(260, 14)
        img_bar = QImage(260, 14, QImage.Format.Format_ARGB32)
        for style in ("blocks", "led_pills"):
            bar.apply_theme(pal, style)
            for val in (0.0, 1.5, 42.3, 100.0):
                bar.set_value(val, animate=False)
                bar._peak = 80.0
                painter = QPainter(img_bar)
                bar.render(painter)
                painter.end()

        # Exercise batched HtopCoreMatrix rendering across all 8 designs and 16/64/128 cores
        mat = HtopCoreMatrix(pal)
        img_mat = QImage(340, 220, QImage.Format.Format_ARGB32)
        for core_count in (16, 64, 128):
            totals = [(i * 7) % 100 for i in range(core_count)]
            splits = [(t * 0.7, t * 0.2, t * 0.1) for t in totals]
            mat.set_cores(splits, animate=False)
            for mode in ("htop", "heat"):
                mat.set_mode(mode)
                for did in DESIGN_ORDER:
                    des = get_design(did)
                    mat.apply_design_and_theme(des, get_theme(des.default_palette, "", did))
                    mat.resize(340, 220)
                    painter = QPainter(img_mat)
                    mat.render(painter)
                    painter.end()


if __name__ == "__main__":
    unittest.main()
