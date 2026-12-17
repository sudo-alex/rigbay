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


if __name__ == "__main__":
    unittest.main()
