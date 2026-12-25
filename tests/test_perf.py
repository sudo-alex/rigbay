"""Performance regression tests and GUI-thread tick benchmark (Phase 3: P1-P4)."""

from __future__ import annotations

import time
import unittest
from types import SimpleNamespace
from unittest.mock import patch

from rigbay.collectors.dcc import ProcessDccCollector


class TestPhase3Performance(unittest.TestCase):
    def test_p1_process_scan_background_and_lazy_cmdline(self) -> None:
        """ProcessDccCollector runs off the GUI thread and only fetches cmdline for processes passing filters."""
        cmdline_calls: list[int] = []

        class _FakeProc:
            def __init__(self, pid: int, name: str, rss_bytes: int, cpu_pct: float) -> None:
                self.info = {
                    "pid": pid,
                    "name": name,
                    "memory_info": SimpleNamespace(rss=rss_bytes),
                    "cpu_percent": cpu_pct,
                }
                self._pid = pid

            def cmdline(self) -> list[str]:
                cmdline_calls.append(self._pid)
                return [f"/usr/bin/{self.info['name']}"]

        fake_procs = [
            _FakeProc(10, "tiny-idle", 2 * 1024 * 1024, 0.0),      # filtered out
            _FakeProc(11, "tiny-idle-2", 5 * 1024 * 1024, 0.1),    # filtered out
            _FakeProc(20, "houdinifx", 512 * 1024 * 1024, 20.0),   # passes filter
        ]

        # 1) Lazy cmdline: filtered-out processes must NEVER have cmdline() called
        with patch("rigbay.collectors.dcc.psutil.process_iter", return_value=fake_procs):
            pc = ProcessDccCollector(poll_interval_s=2.0, scan_caches=False, auto_start=False)
            snap = pc.sample(gpus=[], llm=None, force=True)
            self.assertEqual(cmdline_calls, [20])
            self.assertEqual(snap.workload_mode, "DCC")

        # 2) Background thread: sample(force=False) returns immediately even when process_iter is slow (80ms)
        def _slow_iter(_attrs=None):
            time.sleep(0.08)
            return fake_procs

        with patch("rigbay.collectors.dcc.psutil.process_iter", side_effect=_slow_iter):
            pc_bg = ProcessDccCollector(poll_interval_s=1.0, scan_caches=False, auto_start=True)
            try:
                t0 = time.perf_counter()
                _ = pc_bg.sample(gpus=[], llm=None, force=False)
                dt_ms = (time.perf_counter() - t0) * 1000.0
                self.assertLess(dt_ms, 15.0, f"Background ProcessDccCollector.sample() blocked GUI thread ({dt_ms:.1f}ms)")
            finally:
                pc_bg.stop()

    def test_p2_nonblocking_gpu_smi_and_win_lhm_readers(self) -> None:
        """Neither nvidia-smi fallback nor Windows LHM HTTP reader blocks the GUI thread."""
        from rigbay.collectors.gpu import GpuCollector
        from rigbay.collectors.system import _WinLhmReader

        # 1) When NVML is absent and nvidia-smi is slow (120ms), GpuCollector.sample() returns immediately
        def _slow_smi(self_gc):
            time.sleep(0.12)
            return None

        with (
            patch("rigbay.collectors.gpu.sys.platform", "linux"),
            patch("rigbay.collectors.gpu.ctypes.CDLL", side_effect=OSError("no nvml")),
            patch("rigbay.collectors.gpu.shutil.which", return_value="/usr/bin/nvidia-smi"),
            patch.object(GpuCollector, "_sample_nvidia_smi", _slow_smi),
        ):
            gc = GpuCollector()
            try:
                t0 = time.perf_counter()
                _ = gc.sample()
                dt_ms = (time.perf_counter() - t0) * 1000.0
                self.assertLess(dt_ms, 20.0, f"GpuCollector.sample() blocked on nvidia-smi ({dt_ms:.1f}ms)")
            finally:
                gc.close()

        # 2) When nvidia-smi binary is absent, fallback disables cleanly (no background thread spawned)
        with (
            patch("rigbay.collectors.gpu.sys.platform", "linux"),
            patch("rigbay.collectors.gpu.ctypes.CDLL", side_effect=OSError("no nvml")),
            patch("rigbay.collectors.gpu.shutil.which", return_value=None),
        ):
            gc_none = GpuCollector()
            try:
                self.assertFalse(gc_none._use_smi_fallback)
                self.assertIsNone(gc_none._bg_thread)
            finally:
                gc_none.close()

        # 2b) Startup wait_initial() lets macOS ioreg / nvidia-smi finish before probe_hardware() builds GPU bays
        from rigbay.collectors.gpu import GpuMetrics

        def _fast_macos(self_gc):
            time.sleep(0.02)
            return [GpuMetrics(index=0, name="Apple M3 Max", short_name="M3 Max", vram_total_mib=65536.0)]

        with (
            patch("rigbay.collectors.gpu.sys.platform", "darwin"),
            patch.object(GpuCollector, "_sample_macos_ioreg_once", _fast_macos),
        ):
            gc_mac = GpuCollector()
            try:
                gc_mac.wait_initial(0.5)
                mac_gpus = gc_mac.sample()
                self.assertEqual(len(mac_gpus), 1)
                self.assertEqual(mac_gpus[0].short_name, "M3 Max")
            finally:
                gc_mac.close()

        # 3) _WinLhmReader runs HTTP probe off the GUI thread (returns immediately even on 120ms slow server)
        reader = _WinLhmReader("http://127.0.0.1:1/data.json")
        try:
            def _slow_open(_req, timeout=0.25):
                time.sleep(0.12)
                raise OSError("timeout")

            with patch.object(reader._opener, "open", side_effect=_slow_open):
                t0 = time.perf_counter()
                res = reader.sample()
                dt_ms = (time.perf_counter() - t0) * 1000.0
                self.assertEqual(res, ([], [], {}))
                self.assertLess(dt_ms, 20.0, f"_WinLhmReader.sample() blocked GUI thread ({dt_ms:.1f}ms)")
        finally:
            reader.stop()

        # 3b) _WinLhmReader.wait_initial() populates cache for startup probe_hardware() when LHM responds
        import io
        import json

        lhm_payload = json.dumps({
            "Children": [
                {
                    "Text": "AMD Ryzen",
                    "ImageURL": "images_icon/cpu.png",
                    "Children": [
                        {"Text": "Temperatures", "Children": [{"Text": "Core (Tctl/Tdie)", "Value": "54.0 °C"}]}
                    ],
                }
            ]
        }).encode("utf-8")

        class _FakeResp(io.BytesIO):
            def __enter__(self):
                return self

            def __exit__(self, *_a):
                self.close()

        reader_ok = _WinLhmReader("http://127.0.0.1:8085/data.json")
        try:
            with patch.object(reader_ok._opener, "open", return_value=_FakeResp(lhm_payload)):
                reader_ok.wait_initial(0.5)
                temps, _fans, _nvme = reader_ok.sample()
                self.assertTrue(any(t.category == "cpu" and abs(t.temp_c - 54.0) < 0.5 for t in temps))
        finally:
            reader_ok.stop()

    def test_p3_hidden_main_and_dock_bar_throttle_polling_and_stop_animations(self) -> None:
        """Hiding both HUD and Edge Dock Bar stops 30 FPS animations and slows polling; showing restores full speed."""
        from PyQt6.QtWidgets import QApplication

        from rigbay.config import RigbayConfig
        from rigbay.ui.main_window import RigbayWindow

        app = QApplication.instance() or QApplication([])
        cfg = RigbayConfig(
            show_tray=False,
            kwin_blur=False,
            boot_animation=False,
            animations=True,
            refresh_ms=1000,
            _ephemeral=True,
        )
        win = RigbayWindow(cfg)
        try:
            win.show()
            app.processEvents()
            self.assertTrue(win._anim_timer.isActive())
            self.assertEqual(win._timer.interval(), 1000)

            # Hide main window -> animations stop and timer slows to >= 5s
            win.hide()
            app.processEvents()
            self.assertFalse(win._anim_timer.isActive())
            self.assertGreaterEqual(win._timer.interval(), 5000)

            # Enter Dock Bar mode -> animations resume at normal poll rate; then hiding Dock Bar stops them again
            win.set_dock_mode(True)
            app.processEvents()
            self.assertTrue(win.dock_bar.isVisible())
            self.assertTrue(win._anim_timer.isActive())
            self.assertEqual(win._timer.interval(), 1000)

            win.dock_bar.hide()
            app.processEvents()
            self.assertFalse(win._anim_timer.isActive(), "Hiding Edge Dock Bar must stop 30 FPS anim timer")
            self.assertGreaterEqual(win._timer.interval(), 5000)

            # Show main window again -> full speed restored
            win.set_dock_mode(False)
            app.processEvents()
            self.assertTrue(win._anim_timer.isActive())
            self.assertEqual(win._timer.interval(), 1000)
        finally:
            win._quitting = True
            win.close()
            app.processEvents()

    def test_p4_opacity_slider_debounces_save_skips_redundant_x11_and_tray(self) -> None:
        """Dragging set_opacity across 30 steps debounces disk writes, skips tray menu rebuilds, and caches X11 atoms."""
        from PyQt6.QtWidgets import QApplication

        from rigbay.config import RigbayConfig
        from rigbay.ui.main_window import RigbayWindow

        app = QApplication.instance() or QApplication([])
        cfg = RigbayConfig(
            show_tray=False,
            kwin_blur=True,
            boot_animation=False,
            opacity=0.70,
            opacity_mode="glass",
            _ephemeral=True,
        )
        win = RigbayWindow(cfg)
        try:
            win.show()
            app.processEvents()
            with (
                patch.object(win._cfg, "save") as save_mock,
                patch.object(win, "_rebuild_tray_menu") as tray_mock,
                patch("rigbay.ui.main_window.IS_LINUX", True),
                patch("rigbay.ui.main_window.is_wayland_platform", return_value=False),
                patch("rigbay.ui.main_window.set_x11_window_opacity") as x11_op_mock,
                patch("rigbay.ui.main_window.set_kwin_blur") as x11_blur_mock,
            ):
                for step in range(30):
                    win.set_opacity(0.35 + step * 0.02)
                # 0 synchronous disk saves & 0 tray menu rebuilds during slider drag!
                save_mock.assert_not_called()
                tray_mock.assert_not_called()
                self.assertTrue(win._save_debounce_timer.isActive())
                # In glass mode win_op stays 1.0 and blur size is unchanged -> at most 1 X11 call across 30 steps
                self.assertLessEqual(x11_op_mock.call_count, 1)
                self.assertLessEqual(x11_blur_mock.call_count, 1)

                # Flushing the debounce timer persists once
                win._flush_debounced_save()
                save_mock.assert_called_once()
        finally:
            win._quitting = True
            win.close()
            app.processEvents()

    def test_phase3_60_tick_offscreen_benchmark(self) -> None:
        """60 offscreen ticks with all live telemetry sections expanded stay well within GUI-thread latency bounds."""
        import statistics

        from PyQt6.QtWidgets import QApplication

        from rigbay.config import RigbayConfig
        from rigbay.ui.main_window import RigbayWindow

        app = QApplication.instance() or QApplication([])
        cfg = RigbayConfig(show_tray=False, kwin_blur=False, boot_animation=False, _ephemeral=True)
        win = RigbayWindow(cfg)
        try:
            for sec in win._sections.values():
                if sec.module_id not in ("diskmap", "packages"):
                    sec.set_expanded(True, animate=False)
            win.show()
            app.processEvents()
            win.tick()
            app.processEvents()

            tick_ms: list[float] = []
            for _ in range(60):
                t0 = time.perf_counter()
                win.tick()
                tick_ms.append((time.perf_counter() - t0) * 1000.0)
                app.processEvents()

            med = statistics.median(tick_ms)
            worst = max(tick_ms)
            self.assertLess(med, 20.0, f"Median GUI tick too slow: {med:.2f}ms (worst={worst:.2f}ms)")
            self.assertLess(worst, 150.0, f"Worst GUI tick stalled: {worst:.2f}ms (median={med:.2f}ms)")
        finally:
            win._quitting = True
            win.close()
            app.processEvents()


if __name__ == "__main__":
    unittest.main()
