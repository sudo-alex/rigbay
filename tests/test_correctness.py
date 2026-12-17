"""Correctness regression tests for Rigbay (Phase 2: C1-C8)."""

from __future__ import annotations

import unittest

from PyQt6.QtWidgets import QApplication

from rigbay.config import RigbayConfig
from rigbay.ui.main_window import RigbayWindow


class TestPhase2Correctness(unittest.TestCase):
    def test_c1_section_toggle_without_animations_applies_immediately(self) -> None:
        """With animations disabled (--no-animations), section toggle expands/collapses immediately without stalling."""
        app = QApplication.instance() or QApplication([])
        cfg = RigbayConfig(
            show_tray=False,
            kwin_blur=False,
            boot_animation=False,
            animations=False,
            _ephemeral=True,
        )
        win = RigbayWindow(cfg)
        try:
            win.show()
            app.processEvents()
            self.assertFalse(win._anim_timer.isActive())
            sec = win._sections["memory"]
            sec.set_expanded(False, animate=False)
            app.processEvents()
            self.assertFalse(sec.is_expanded)
            self.assertFalse(sec._body_wrap.isVisible())

            # Toggle open -> must apply immediately (no stuck _animating or 0-height body)
            sec.toggle()
            app.processEvents()
            self.assertTrue(sec.is_expanded)
            self.assertFalse(sec._animating)
            self.assertTrue(sec._body_wrap.isVisible())
            self.assertGreater(sec._body_wrap.maximumHeight(), 0)

            # Toggle closed -> must collapse immediately
            sec.toggle()
            app.processEvents()
            self.assertFalse(sec.is_expanded)
            self.assertFalse(sec._animating)
            self.assertFalse(sec._body_wrap.isVisible())
            self.assertEqual(sec._body_wrap.maximumHeight(), 0)
        finally:
            win._quitting = True
            win.close()
            app.processEvents()

    def test_c2_close_without_tray_quits_app(self) -> None:
        """Closing window when show_tray=True but no system tray is available quits cleanly instead of leaving a zombie."""
        from unittest.mock import patch

        app = QApplication.instance() or QApplication([])
        cfg = RigbayConfig(show_tray=True, kwin_blur=False, boot_animation=False, _ephemeral=True)
        with patch("rigbay.ui.main_window.QSystemTrayIcon.isSystemTrayAvailable", return_value=False):
            win = RigbayWindow(cfg)
        self.assertIsNone(win._tray)
        with patch.object(app, "quit") as quit_mock:
            win.show()
            app.processEvents()
            win.close()
            app.processEvents()
        quit_mock.assert_called_once()
        self.assertTrue(win._quitting)
        self.assertTrue(win._workers_shutdown)
        self.assertFalse(win._timer.isActive())

    def test_c3_auto_profile_ephemeral_and_full_restore(self) -> None:
        """Auto-profiles do not persist temporary state, restore window_mode/opacity/flags cleanly on IDLE, and restore baseline on quit."""
        from unittest.mock import patch

        app = QApplication.instance() or QApplication([])
        cfg = RigbayConfig(
            show_tray=False,
            kwin_blur=False,
            boot_animation=False,
            design="braun",
            palette="braun-orange",
            opacity=0.88,
            window_mode="float",
            auto_profile=True,
            auto_profile_game="GAMING HUD",
            _ephemeral=True,
        )
        win = RigbayWindow(cfg)
        try:
            win.show()
            app.processEvents()
            with (
                patch.object(win._cfg, "save") as save_mock,
                patch.object(win, "_apply_window_flags", wraps=win._apply_window_flags) as flags_mock,
                patch.object(win, "_apply_transparency", wraps=win._apply_transparency) as trans_mock,
                patch.object(win, "_sync_mode_buttons", wraps=win._sync_mode_buttons) as btns_mock,
            ):
                # Trigger GAME auto-profile (needs 2 ticks)
                win._handle_auto_profile("GAME")
                win._handle_auto_profile("GAME")
                self.assertEqual(win._cfg.design, "cyberdeck")
                self.assertEqual(win._cfg.window_mode, "top")
                self.assertAlmostEqual(win._cfg.opacity, 0.58, places=2)
                save_mock.assert_not_called()

                flags_mock.reset_mock()
                trans_mock.reset_mock()
                btns_mock.reset_mock()

                # Return to IDLE (needs 6 ticks) -> must restore full baseline via apply path
                for _ in range(6):
                    win._handle_auto_profile("IDLE")
                self.assertEqual(win._cfg.design, "braun")
                self.assertEqual(win._cfg.palette, "braun-orange")
                self.assertEqual(win._cfg.window_mode, "float")
                self.assertAlmostEqual(win._cfg.opacity, 0.88, places=2)
                self.assertEqual(win._btn_mode.text(), "FLT")
                self.assertGreaterEqual(flags_mock.call_count, 1)
                self.assertGreaterEqual(trans_mock.call_count, 1)
                self.assertGreaterEqual(btns_mock.call_count, 1)
                save_mock.assert_not_called()

                # Re-enter GAME and quit_app() mid-game -> saved config must be baseline, not GAMING HUD
                win._handle_auto_profile("GAME")
                win._handle_auto_profile("GAME")
                self.assertEqual(win._cfg.design, "cyberdeck")
                with patch.object(app, "quit"):
                    win.quit_app()
                self.assertEqual(win._cfg.design, "braun")
                self.assertEqual(win._cfg.window_mode, "float")
                self.assertAlmostEqual(win._cfg.opacity, 0.88, places=2)
                save_mock.assert_called_once()
        finally:
            win._quitting = True
            win.close()
            app.processEvents()

    def test_c4_dir_size_fast_truncation_flag_and_lower_bound_rendering(self) -> None:
        """_dir_size_fast reports truncated=True when max_entries is exceeded, and UI displays '≥' lower-bound markers."""
        from pathlib import Path
        import tempfile
        import threading
        from PyQt6.QtWidgets import QLabel
        from rigbay.collectors.storage import DirEntryUsage, _dir_size_fast
        from rigbay.theme import get_theme
        from rigbay.ui.modules import _UsageRow

        with tempfile.TemporaryDirectory() as td:
            root = Path(td)
            for i in range(12):
                (root / f"f{i}.bin").write_bytes(b"x" * 1024)
            cancel = threading.Event()
            sz_full, trunc_full = _dir_size_fast(str(root), cancel, max_entries=100)
            self.assertFalse(trunc_full)
            self.assertGreaterEqual(sz_full, 12 * 1024)

            sz_cap, trunc_cap = _dir_size_fast(str(root), cancel, max_entries=5)
            self.assertTrue(trunc_cap)
            self.assertGreater(sz_cap, 0)
            self.assertLess(sz_cap, sz_full)

        _ = QApplication.instance() or QApplication([])
        pal = get_theme("romulus-crt")
        row = _UsageRow(DirEntryUsage("big", "/tmp/big", 4 * 1024**3, True, truncated=True), 4 * 1024**3, 4 * 1024**3, pal)
        texts = [lbl.text() for lbl in row.findChildren(QLabel)]
        self.assertTrue(any("≥" in t for t in texts), f"Expected '≥' lower-bound prefix in labels, got {texts}")

    def test_c5_menu_actions_work_while_main_window_hidden(self) -> None:
        """save_custom_view, toggle_expand_all, set_all_expanded, and Modules checkmarks use isHidden(), not isVisible()."""
        app = QApplication.instance() or QApplication([])
        cfg = RigbayConfig(show_tray=False, kwin_blur=False, boot_animation=False, _ephemeral=True)
        win = RigbayWindow(cfg)
        try:
            # Main window is hidden (as in dock-bar or tray-hidden mode)
            win.hide()
            app.processEvents()
            self.assertFalse(win.isVisible())

            # Modules submenu checkmarks must reflect non-hidden modules, not all-unchecked!
            menu = win._build_context_menu(include_show_hide=False)
            mmenu = next(a.menu() for a in menu.actions() if a.menu() and a.text() == "Modules")
            checked_count = sum(1 for a in mmenu.actions() if a.isChecked())
            self.assertGreater(checked_count, 0, "Modules submenu must keep checkmarks when main window is hidden")
            menu.deleteLater()

            # save_custom_view must NOT save {} while hidden
            win.save_custom_view("HIDDEN_OK")
            self.assertIn("HIDDEN_OK", win._cfg.custom_views)
            self.assertGreater(len(win._cfg.custom_views["HIDDEN_OK"]), 0)

            # set_all_expanded & toggle_expand_all must operate on non-hidden sections while hidden
            win.set_all_expanded(False)
            self.assertTrue(all(not s.is_expanded for s in win._sections.values() if not s.isHidden()))
            win.toggle_expand_all()
            self.assertTrue(all(s.is_expanded for s in win._sections.values() if not s.isHidden()))
        finally:
            win._quitting = True
            win.close()
            app.processEvents()

    def test_c6_cancellable_pkg_and_scan_workers_safe_shutdown(self) -> None:
        """PackageCollector supports cooperative cancellation and shutting down live QThreads detaches safely without abort."""
        import threading
        import time
        from unittest.mock import patch
        from PyQt6.QtCore import QThread
        from rigbay.collectors.packages import PackageCollector, PackageInventory
        from rigbay.theme import get_theme
        from rigbay.ui.modules import _DETACHED_WORKERS, PackagesModuleBody, _retire_qthread

        # 1) Pre-cancelled PackageCollector returns immediately with empty inventory
        ev = threading.Event()
        ev.set()
        inv = PackageCollector.collect_all(cancel=ev)
        self.assertEqual(inv.entries, [])

        # 2) PackagesModuleBody.shutdown cancels a slow _PkgWorker cleanly
        app = QApplication.instance() or QApplication([])
        pal = get_theme("romulus-crt")
        body = PackagesModuleBody(pal, sources=["pip"])
        started = threading.Event()

        def _slow_collect(cancel=None):
            started.set()
            for _ in range(50):
                if cancel is not None and cancel.is_set():
                    return PackageInventory()
                time.sleep(0.02)
            return PackageInventory()

        with patch.object(PackageCollector, "collect_all", side_effect=_slow_collect):
            body.reload_packages()
            self.assertTrue(started.wait(timeout=1.5))
            t0 = time.monotonic()
            body.shutdown()
            self.assertLess(time.monotonic() - t0, 1.0)
            self.assertIsNone(body._worker)

        # 3) Stubborn QThread that outlives wait_ms is detached from parent (no QThread destroy abort!)
        release = threading.Event()

        class _StubbornThread(QThread):
            def run(self) -> None:
                release.wait(timeout=1.5)

        t = _StubbornThread(body)
        t.start()
        _retire_qthread(t, wait_ms=20)
        self.assertIsNone(t.parent())
        self.assertIn(t, _DETACHED_WORKERS)
        release.set()
        t.wait(1500)
        app.processEvents()
        self.assertNotIn(t, _DETACHED_WORKERS)
        body.deleteLater()
        app.processEvents()

    def test_c7_hostile_config_values_never_crash_and_backup_repaired(self) -> None:
        """Hostile config.json values (1e999, NaN, null profile opacity, deep nesting, 10MB) never crash startup or slots."""
        from pathlib import Path
        import tempfile

        with tempfile.TemporaryDirectory() as td:
            root = Path(td)

            # 1) 1e999 (JSON parses as inf -> OverflowError in int()), NaN/inf floats, and bad profile fields
            p_inf = root / "inf_cfg.json"
            p_inf.write_text(
                '{"config_version": 2, "width": 1e999, "height": -1e999, "opacity": "NaN", '
                '"profiles": {"HOSTILE": {"design": "lcars", "opacity": null, "window_mode": 123, "dock_mode": 0}}}',
                encoding="utf-8",
            )
            cfg = RigbayConfig.load(p_inf)
            self.assertEqual(cfg.width, 472)
            self.assertEqual(cfg.height, 860)
            self.assertAlmostEqual(cfg.opacity, 0.78, places=2)
            self.assertIn("HOSTILE", cfg.profiles)
            self.assertNotIn("opacity", cfg.profiles["HOSTILE"])
            self.assertNotIn("window_mode", cfg.profiles["HOSTILE"])
            self.assertTrue(any(root.glob("inf_cfg.repaired-*.bak")), "Repaired v2 config must be backed up")

            # Applying the sanitized profile inside a live RigbayWindow must NOT raise in Qt slot
            app = QApplication.instance() or QApplication([])
            cfg.show_tray = False
            cfg.kwin_blur = False
            cfg.boot_animation = False
            cfg._ephemeral = True
            win = RigbayWindow(cfg)
            try:
                self.assertTrue(win.apply_profile("HOSTILE", animate=False))
                self.assertEqual(win._design.id, "lcars")
            finally:
                win._quitting = True
                win.close()
                app.processEvents()

            # 2) Deeply nested JSON recovers cleanly with backup
            p_nest = root / "nested.json"
            p_nest.write_text("[" * 2000 + "]" * 2000, encoding="utf-8")
            rec_nest = RigbayConfig.load(p_nest)
            self.assertEqual(rec_nest.width, 472)
            self.assertTrue(any(root.glob("nested.corrupt-*.bak")))

            # 3) 10 MB oversized file is rejected before json.loads and backed up
            p_big = root / "ten_mb.json"
            with p_big.open("wb") as fh:
                fh.write(b'{"x":"')
                fh.write(b"A" * (10 * 1024 * 1024))
                fh.write(b'"}')
            rec_big = RigbayConfig.load(p_big)
            self.assertEqual(rec_big.width, 472)
            self.assertTrue(any(root.glob("ten_mb.corrupt-*.bak")))


if __name__ == "__main__":
    unittest.main()
