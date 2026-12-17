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


if __name__ == "__main__":
    unittest.main()
