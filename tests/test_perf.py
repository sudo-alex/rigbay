"""Performance regression tests and GUI-thread tick benchmark (Phase 3: P1-P4)."""

from __future__ import annotations

import time
from types import SimpleNamespace
import unittest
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
            patch("rigbay.collectors.gpu.ctypes.CDLL", side_effect=OSError("no nvml")),
            patch("rigbay.collectors.gpu.shutil.which", return_value=None),
        ):
            gc_none = GpuCollector()
            try:
                self.assertFalse(gc_none._use_smi_fallback)
                self.assertIsNone(gc_none._bg_thread)
            finally:
                gc_none.close()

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


if __name__ == "__main__":
    unittest.main()
