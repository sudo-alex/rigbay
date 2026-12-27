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
        import tempfile
        import threading
        from pathlib import Path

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
        import tempfile
        from pathlib import Path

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

    def test_c8_negative_coords_caution_keys_regexes_sizes_kernels_and_bg_path(self) -> None:
        """Verify all 7 C8 correctness fixes: negative x/y, caution dismissal keys, anchored process tags, sizes, kernels, relative bg path."""
        import os
        import tempfile
        from pathlib import Path
        from unittest.mock import MagicMock, patch

        from PyQt6.QtCore import QPoint, QRect, Qt
        from PyQt6.QtTest import QTest

        from rigbay.collectors.gpu import classify_process_tag
        from rigbay.collectors.packages import _parse_human_size_kb
        from rigbay.collectors.storage import detect_old_kernels_from_dpkg_status
        from rigbay.theme import get_theme
        from rigbay.ui.widgets import CautionBanner

        # 1) Negative multi-monitor coordinates are preserved & restored when intersecting a screen
        app = QApplication.instance() or QApplication([])
        cfg_neg = RigbayConfig(show_tray=False, kwin_blur=False, boot_animation=False, x=-1200, y=50, _ephemeral=True)
        cfg_neg.clamp()
        self.assertEqual(cfg_neg.x, -1200)
        self.assertEqual(cfg_neg.y, 50)
        fake_scr = MagicMock()
        fake_scr.availableGeometry.return_value = QRect(-1920, 0, 1920, 1080)
        with (
            patch("rigbay.ui.main_window.is_wayland_platform", return_value=False),
            patch("rigbay.ui.main_window.QApplication.screens", return_value=[fake_scr]),
        ):
            win = RigbayWindow(cfg_neg)
            try:
                self.assertEqual(win.x(), -1200)
                self.assertEqual(win.y(), 50)
            finally:
                win._quitting = True
                win.close()
                app.processEvents()

        # Legacy (-1, -1) config migrates to (None, None)
        with tempfile.TemporaryDirectory() as td:
            p = Path(td) / "legacy_xy.json"
            p.write_text('{"config_version": 2, "x": -1, "y": -1}', encoding="utf-8")
            loaded = RigbayConfig.load(p)
            self.assertIsNone(loaded.x)
            self.assertIsNone(loaded.y)

        # 2) CautionBanner dismissal keyed on alert identity (reading drift 83°C -> 84°C stays dismissed!)
        banner = CautionBanner(get_theme("romulus-crt"))
        banner.resize(300, 23)
        banner.set_alerts(["GPU0 83°C"], "gpu:0", alert_keys=["gpu_temp:0"])
        self.assertTrue(banner.isVisible())
        QTest.mouseClick(banner, Qt.MouseButton.RightButton, pos=QPoint(10, 10))
        self.assertFalse(banner.isVisible())
        banner.set_alerts(["GPU0 84°C"], "gpu:0", alert_keys=["gpu_temp:0"])
        self.assertFalse(banner.isVisible(), "Dismissed alert must stay dismissed when live value changes")
        banner.set_alerts(["GPU0 84°C", "CPU 88°C"], "gpu:0", alert_keys=["gpu_temp:0", "cpu_temp"])
        self.assertTrue(banner.isVisible(), "A new alert identity must re-open the caution banner")
        banner.deleteLater()

        # 3) Anchored process regexes avoid false positives & idle Steam client is not tagged GAME
        self.assertEqual(classify_process_tag("systemd-resolved", "/usr/lib/systemd/systemd-resolved"), "")
        self.assertEqual(classify_process_tag("mariadbd", "/usr/sbin/mariadbd"), "")
        self.assertEqual(classify_process_tag("protonvpn-app", "/usr/bin/protonvpn-app"), "")
        self.assertEqual(classify_process_tag("smartgit", "/opt/smartgit/bin/smartgit.sh"), "")
        self.assertEqual(classify_process_tag("steam", "/usr/bin/steam -silent"), "")
        self.assertEqual(classify_process_tag("steamwebhelper", "/home/u/.steam/steamwebhelper"), "")
        self.assertEqual(classify_process_tag("resolve", "/opt/resolve/bin/resolve"), "DCC")
        self.assertEqual(classify_process_tag("mari", "/opt/Mari7.0/bin/mari"), "DCC")
        self.assertEqual(classify_process_tag("cs2", "/home/u/.steam/steamapps/common/Counter-Strike/cs2"), "GAME")
        self.assertEqual(classify_process_tag("vllm", "python -m vllm.entrypoints"), "LLM")

        # 3b) LLM_PATTERNS keeps capture group 1 intact for Python-hosted LLMs (_classify_process)
        from rigbay.collectors.gpu import LLM_PATTERNS
        m_vllm = LLM_PATTERNS.search("python3 -m vllm.entrypoints.openai.api_server")
        self.assertIsNotNone(m_vllm)
        self.assertEqual(m_vllm.group(1).lower(), "vllm")
        m_comfy = LLM_PATTERNS.search("python.exe ComfyUI/main.py")
        self.assertIsNotNone(m_comfy)
        self.assertEqual(m_comfy.group(1).lower(), "comfyui")

        # 4) _parse_human_size_kb handles US thousands commas, European decimal commas, and European thousands+decimal
        self.assertEqual(_parse_human_size_kb("1,234.5 MB"), int(1234.5 * 1024))
        self.assertEqual(_parse_human_size_kb("1,234 MB"), 1234 * 1024)
        self.assertEqual(_parse_human_size_kb("412,5 MB"), int(412.5 * 1024))
        self.assertEqual(_parse_human_size_kb("1.234,5 MB"), int(1234.5 * 1024))

        # 5) Old-kernel detector ignores newer kernels AND doesn't skip shorter prefix versions (6.8.0-4 vs 6.8.0-45)
        dpkg_sample = (
            "Package: linux-headers-6.8.0-4\nStatus: install ok installed\nInstalled-Size: 12000\n\n"
            "Package: linux-image-6.8.0-40-generic\nStatus: install ok installed\nInstalled-Size: 15000\n\n"
            "Package: linux-image-6.8.0-45-generic\nStatus: install ok installed\nInstalled-Size: 15000\n\n"
            "Package: linux-image-6.12.0-10-generic\nStatus: install ok installed\nInstalled-Size: 16000\n\n"
        )
        old_vers, _ = detect_old_kernels_from_dpkg_status(dpkg_sample, "6.8.0-45-generic")
        self.assertEqual(old_vers, ["6.8.0-4", "6.8.0-40-generic"])
        self.assertEqual(detect_old_kernels_from_dpkg_status(dpkg_sample, ""), ([], 0))

        # 6) Relative --bg-image path is normalized to absolute
        cfg_bg = RigbayConfig(background_image="./relative_art.png", _ephemeral=True)
        cfg_bg.clamp()
        self.assertTrue(os.path.isabs(cfg_bg.background_image))
        self.assertTrue(cfg_bg.background_image.endswith("relative_art.png"))

    def test_windows_lhm_setup_menu_and_releases_link(self) -> None:
        """Windows menu & command palette expose LibreHardwareMonitor setup link; hidden on Linux."""
        from unittest.mock import MagicMock, patch

        from rigbay.ui.main_window import LHM_RELEASES_URL

        app = QApplication.instance() or QApplication([])
        cfg = RigbayConfig(show_tray=False, kwin_blur=False, boot_animation=False, _ephemeral=True)
        win = RigbayWindow(cfg)
        try:
            with patch("rigbay.ui.main_window.IS_WINDOWS", True):
                menu_w = win._build_context_menu(include_show_hide=False)
                smenu = next(a.menu() for a in menu_w.actions() if a.menu() and "Display & Speed" in a.text())
                labels = [a.text() for a in smenu.actions()]
                self.assertTrue(any("LibreHardwareMonitor" in lbl for lbl in labels))
                menu_w.deleteLater()

                win._refresh_command_palette()
                cmd_ids = [cid for cid, _lbl, _kw in win._cmd_palette._commands]
                self.assertIn("act:win_lhm", cmd_ids)

                fake_btn = MagicMock()
                fake_box = MagicMock()
                fake_box.addButton.side_effect = [fake_btn, MagicMock()]
                fake_box.clickedButton.return_value = fake_btn
                with (
                    patch("rigbay.ui.main_window.QMessageBox", return_value=fake_box),
                    patch("rigbay.ui.main_window.open_url") as open_mock,
                ):
                    win.show_windows_lhm_setup()
                    open_mock.assert_called_once_with(LHM_RELEASES_URL)

            with patch("rigbay.ui.main_window.IS_WINDOWS", False):
                menu_l = win._build_context_menu(include_show_hide=False)
                smenu_l = next(a.menu() for a in menu_l.actions() if a.menu() and "Display & Speed" in a.text())
                labels_l = [a.text() for a in smenu_l.actions()]
                self.assertFalse(any("LibreHardwareMonitor" in lbl for lbl in labels_l))
                menu_l.deleteLater()
        finally:
            win._quitting = True
            win.close()
            app.processEvents()

    def test_prerelease_hardening_regressions(self) -> None:
        """Verify 400-digit JSON ints, malformed IPv6 URLs, CautionBanner subset dismiss, and blur cache sync."""
        import tempfile
        from pathlib import Path
        from unittest.mock import patch

        from rigbay.collectors.llm import _normalize_explicit_endpoint
        from rigbay.platform_os import open_path, open_url
        from rigbay.theme import get_theme
        from rigbay.ui.widgets import CautionBanner

        # 1) 400-digit integer + invalid IPv6 URL + uppercase scheme in config.json never crash load()/clamp()
        with tempfile.TemporaryDirectory() as td:
            cfg_file = Path(td) / "config.json"
            huge_json = (
                '{"config_version": 2, "width": ' + ("9" * 400)
                + ', "llm_endpoint": "http://[::1", "opacity": 0.78}'
            )
            cfg_file.write_text(huge_json, encoding="utf-8")
            loaded = RigbayConfig.load(cfg_file)
            self.assertEqual(loaded.width, 1400)
            self.assertEqual(loaded.llm_endpoint, "")

        # Uppercase HTTPS scheme normalizes cleanly to lowercase https://
        self.assertEqual(_normalize_explicit_endpoint("HTTPS://llm.internal:8443/"), "https://llm.internal:8443")
        self.assertEqual(_normalize_explicit_endpoint("http://[::1"), "")
        self.assertEqual(_normalize_explicit_endpoint("http://127.0.0.1:99999"), "")
        self.assertFalse(open_url("http://[::1"))
        self.assertFalse(open_path("bad\x00path"))

        # 2) CautionBanner subset dismissal: resolving 1 of 2 dismissed alerts must NOT re-open banner
        app = QApplication.instance() or QApplication([])
        banner = CautionBanner(get_theme("romulus-crt"))
        banner.set_alerts(["GPU0 84°C", "CPU 88°C"], "gpu:0", alert_keys=["gpu_temp:0", "cpu_temp"])
        self.assertFalse(banner.isHidden())
        banner._dismissed_keys = {"gpu_temp:0", "cpu_temp"}
        banner.setVisible(False)
        # CPU cools down, GPU still hot -> stays dismissed
        banner.set_alerts(["GPU0 85°C"], "gpu:0", alert_keys=["gpu_temp:0"])
        self.assertTrue(banner.isHidden())
        # Brand new NVMe alert -> re-opens banner
        banner.set_alerts(["GPU0 85°C", "NVME0 70°C"], "gpu:0", alert_keys=["gpu_temp:0", "nvme_temp:nvme0"])
        self.assertFalse(banner.isHidden())
        banner.deleteLater()

        # 3) Toggling blur ON then switching to solid mode clears blur cleanly (no stale cache)
        cfg = RigbayConfig(show_tray=False, kwin_blur=False, opacity_mode="glass", opacity=0.78, boot_animation=False, _ephemeral=True)
        win = RigbayWindow(cfg)
        try:
            dwm_calls: list[bool] = []
            with (
                patch("rigbay.ui.main_window.IS_LINUX", False),
                patch("rigbay.ui.main_window.IS_WINDOWS", True),
                patch("rigbay.ui.main_window.set_windows_dwm_blur", side_effect=lambda _w, en: dwm_calls.append(en) or True),
            ):
                win._apply_transparency()
                win.toggle_kwin_blur()
                win.set_opacity_mode("off")
            self.assertEqual(dwm_calls[-2:], [True, False])
        finally:
            win._quitting = True
            win.close()
            app.processEvents()


class TestR1Regressions(unittest.TestCase):
    def test_r1_bars_paint_across_all_designs(self) -> None:
        """PhosphorBar and SegmentedMemBar paint cleanly across all 8 UI designs."""
        from rigbay.theme import DESIGNS, get_theme
        from rigbay.ui.widgets import PhosphorBar, SegmentedMemBar

        app = QApplication.instance() or QApplication([])
        self.assertEqual(len(DESIGNS), 8)
        for did, des in DESIGNS.items():
            pal = get_theme("auto", design_id=did)
            pbar = PhosphorBar(pal, height=10, bar_style=des.bar_style)
            mbar = SegmentedMemBar(pal, height=10, bar_style=des.bar_style)
            try:
                pbar.resize(260, 12)
                mbar.resize(260, 12)
                pbar.set_value(64.0, animate=False)
                mbar.set_values(48.0, 22.0, animate=False)
                pbar.apply_theme(pal, des.bar_style)
                mbar.apply_theme(pal, des.bar_style)
                pbar.step_animation(0.03, 0.1)
                mbar.step_animation(0.03, 0.1)
                self.assertFalse(pbar.grab().isNull(), f"PhosphorBar failed paint for {did}")
                self.assertFalse(mbar.grab().isNull(), f"SegmentedMemBar failed paint for {did}")
            finally:
                pbar.deleteLater()
                mbar.deleteLater()
        app.processEvents()

    def test_r1_command_palette_single_emit_on_click_and_activate(self) -> None:
        """CommandPaletteOverlay emits command_chosen once when both itemClicked and itemActivated fire."""
        from PyQt6.QtWidgets import QWidget

        from rigbay.theme import get_theme
        from rigbay.ui.widgets import CommandPaletteOverlay

        app = QApplication.instance() or QApplication([])
        host = QWidget()
        host.resize(472, 420)
        ov = CommandPaletteOverlay(get_theme("romulus-crt"), host)
        chosen: list[tuple[str, str]] = []
        ov.command_chosen.connect(lambda cid, q: chosen.append((cid, q)))
        try:
            ov.set_commands([("design:lcars", "UI Design -> LCARS", "lcars")])
            ov.open_palette()
            app.processEvents()
            item = ov._list.item(0)
            self.assertIsNotNone(item)
            ov._list.itemClicked.emit(item)
            ov._list.itemActivated.emit(item)
            app.processEvents()
            self.assertEqual(chosen, [("design:lcars", "")])
        finally:
            host.deleteLater()
            app.processEvents()

    def test_r1_tray_menu_rebuild_no_submenu_leak(self) -> None:
        """Repeated win._tray_menu rebuilds do not accumulate leaked child QMenu objects."""
        from unittest.mock import MagicMock

        from PyQt6.QtWidgets import QMenu

        app = QApplication.instance() or QApplication([])
        cfg = RigbayConfig(show_tray=False, kwin_blur=False, boot_animation=False, _ephemeral=True)
        win = RigbayWindow(cfg)
        try:
            mock_tray = MagicMock()
            mock_tray.isVisible.return_value = True
            persistent_menu = QMenu(win)
            win._tray = mock_tray
            win._tray_menu = persistent_menu
            win._cfg.show_tray = True

            win._rebuild_tray_menu()
            app.processEvents()
            baseline = len(persistent_menu.findChildren(QMenu))
            self.assertGreater(baseline, 0)

            for _ in range(15):
                win._rebuild_tray_menu()
                app.processEvents()

            after = len(persistent_menu.findChildren(QMenu))
            self.assertLessEqual(after, baseline, f"Child QMenus leaked: baseline={baseline}, after={after}")
        finally:
            win._tray = None
            win._tray_menu = None
            win._cfg.show_tray = False
            win._quitting = True
            win.close()
            app.processEvents()

    def test_r1_proc_row_confirm_kill_fail_closed_and_create_time(self) -> None:
        """_ProcRow._confirm_kill fails closed on psutil.Error/OSError and aborts on create_time mismatch."""
        import sys
        from unittest.mock import MagicMock, patch

        import psutil

        from rigbay.collectors.dcc import TopProcessEntry
        from rigbay.theme import get_theme
        from rigbay.ui.modules import _ProcRow

        _ = QApplication.instance() or QApplication([])
        row = _ProcRow(get_theme("romulus-crt"))
        try:
            entry = TopProcessEntry(
                99999, "Houdini FX", "/opt/hfs20.5/bin/houdinifx", 25.0, 4.0, 0.0, "DCC", create_time=1000.0
            )
            for exc in (psutil.NoSuchProcess(99999), psutil.AccessDenied(99999), OSError("proc gone")):
                with (
                    patch("rigbay.ui.modules.QMessageBox.question", return_value=16384),
                    patch("rigbay.ui.modules.QMessageBox.warning") as warn_mock,
                    patch("rigbay.ui.modules.os.kill") as kill_mock,
                    patch("psutil.Process", side_effect=exc),
                ):
                    row._confirm_kill(entry)
                    kill_mock.assert_not_called()
                    warn_mock.assert_called_once()

            mismatch_proc = MagicMock()
            mismatch_proc.create_time.return_value = 2500.0
            mismatch_proc.name.return_value = "houdinifx"
            mismatch_proc.cmdline.return_value = ["/opt/hfs20.5/bin/houdinifx"]
            with (
                patch("rigbay.ui.modules.QMessageBox.question", return_value=16384),
                patch("rigbay.ui.modules.QMessageBox.warning") as warn_mock,
                patch("rigbay.ui.modules.os.kill") as kill_mock,
                patch("psutil.Process", return_value=mismatch_proc),
            ):
                row._confirm_kill(entry)
                kill_mock.assert_not_called()
                mismatch_proc.terminate.assert_not_called()
                warn_mock.assert_called_once()

            match_proc = MagicMock()
            match_proc.create_time.return_value = 1000.2
            match_proc.name.return_value = "houdinifx"
            match_proc.cmdline.return_value = ["/opt/hfs20.5/bin/houdinifx"]
            with (
                patch("rigbay.ui.modules.QMessageBox.question", return_value=16384),
                patch("rigbay.ui.modules.QMessageBox.warning") as warn_mock,
                patch("rigbay.ui.modules.os.kill") as kill_mock,
                patch("psutil.Process", return_value=match_proc),
            ):
                row._confirm_kill(entry)
                warn_mock.assert_not_called()
                if sys.platform == "win32":
                    match_proc.terminate.assert_called_once()
                else:
                    kill_mock.assert_called_once()
        finally:
            row.deleteLater()

    def test_r1_llm_prometheus_ignores_non_finite(self) -> None:
        """parse_prometheus_metrics and LlmCollector ignore +Inf/-Inf/NaN safely."""
        import math

        from rigbay.collectors.llm import LlmCollector, parse_prometheus_metrics

        payload = (
            'vllm:generation_tokens_total{model_name="Qwen/Qwen3-32B"} +Inf\n'
            'vllm:prompt_tokens_total{model_name="Qwen/Qwen3-32B"} -Inf\n'
            'vllm:gpu_cache_usage_perc{model_name="Qwen/Qwen3-32B"} NaN\n'
            'vllm:num_requests_running{model_name="Qwen/Qwen3-32B"} +Inf\n'
            'vllm:num_requests_waiting{model_name="Qwen/Qwen3-32B"} 3.0\n'
        )
        parsed, model = parse_prometheus_metrics(payload)
        self.assertEqual(model, "Qwen/Qwen3-32B")
        self.assertEqual(parsed, {"vllm:num_requests_waiting": 3.0})

        col = LlmCollector(auto_start=False)
        m = col._compute_metrics_from_prom(payload, "127.0.0.1:8001", "http://127.0.0.1:8001")
        self.assertIsNotNone(m)
        assert m is not None
        self.assertTrue(math.isfinite(m.tok_per_s))
        self.assertIsNone(m.kv_cache_pct)
        self.assertEqual(m.requests_running, 0)
        self.assertEqual(m.requests_waiting, 3)

    def test_r1_verify_live_capture_failure_does_not_fallback(self) -> None:
        """run_verify(live=True) fails cleanly with non-zero exit when live screen capture returns None."""
        import json
        import tempfile
        from pathlib import Path
        from unittest.mock import patch

        from rigbay.tools import verify
        from rigbay.x11_effects import X11DiagInfo

        with tempfile.TemporaryDirectory() as td:
            out_dir = Path(td)
            fake_diag = X11DiagInfo(True, ":0", True, 0, 32, None, 0, "ok")
            with (
                patch.object(verify, "is_wayland_platform", return_value=False),
                patch.object(verify, "grab_x11_root_region", return_value=None),
                patch.object(verify, "_capture_live_screen_region", return_value=None),
                patch.object(verify, "get_physical_window_rect", return_value=None),
                patch.object(verify, "inspect_x11_window", return_value=fake_diag),
                patch.object(verify, "_probe_environment", return_value={"DISPLAY": ":0", "XDG_CURRENT_DESKTOP": ""}),
                patch.object(verify.time, "sleep", return_value=None),
            ):
                rc = verify.run_verify(live=True, out_dir=out_dir)

            self.assertNotEqual(rc, 0)
            rep = json.loads((out_dir / "verify_live_report.json").read_text(encoding="utf-8"))
            self.assertTrue(rep["capture_failed"])
            self.assertTrue(all(r["passed"] is False for r in rep["results"]))

    def test_r1_config_v3_migrations_and_no_spurious_backups(self) -> None:
        """v2 (-1,-1) migrates to (None,None), v3 (-1,-1) persists, null opacity_mode->off, and valid tilde/slash skip .repaired."""
        import json
        import os
        import tempfile
        from pathlib import Path

        from rigbay.config import CONFIG_SCHEMA_VERSION

        self.assertEqual(CONFIG_SCHEMA_VERSION, 3)
        with tempfile.TemporaryDirectory() as td:
            root = Path(td)

            # v2 (-1, -1) -> (None, None) + v2.bak.json, no .repaired
            p_v2 = root / "cfg_v2.json"
            p_v2.write_text(json.dumps({"config_version": 2, "x": -1, "y": -1}), encoding="utf-8")
            c_v2 = RigbayConfig.load(p_v2)
            self.assertIsNone(c_v2.x)
            self.assertIsNone(c_v2.y)
            self.assertTrue((root / "cfg_v2.v2.bak.json").exists())
            self.assertFalse(any(root.glob("cfg_v2.repaired-*.bak")))

            # v3 (-1, -1) stays (-1, -1) with zero backups
            p_v3 = root / "cfg_v3.json"
            p_v3.write_text(json.dumps({"config_version": 3, "x": -1, "y": -1}), encoding="utf-8")
            c_v3 = RigbayConfig.load(p_v3)
            self.assertEqual((c_v3.x, c_v3.y), (-1, -1))
            self.assertFalse(any(root.glob("cfg_v3*.bak*")))

            # opacity_mode: null -> "off", tilde background_image, trailing-slash llm_endpoint -> no .repaired
            p_norm = root / "cfg_norm.json"
            p_norm.write_text(
                json.dumps(
                    {
                        "config_version": 3,
                        "opacity_mode": None,
                        "background_image": "~/rigbay_wall.png",
                        "llm_endpoint": "http://127.0.0.1:8000/",
                    }
                ),
                encoding="utf-8",
            )
            c_norm = RigbayConfig.load(p_norm)
            self.assertEqual(c_norm.opacity_mode, "off")
            self.assertEqual(c_norm.background_image, os.path.abspath(os.path.expanduser("~/rigbay_wall.png")))
            self.assertEqual(c_norm.llm_endpoint, "http://127.0.0.1:8000")
            self.assertFalse(any(root.glob("cfg_norm.repaired-*.bak")))

    def test_r1_network_keeps_local_area_connection_drops_loopback(self) -> None:
        """network.py keeps 'Local Area Connection*' while dropping 'lo' and 'lo0'."""
        from rigbay.collectors.network import _is_skipped_iface, parse_proc_net_dev

        self.assertFalse(_is_skipped_iface("Local Area Connection"))
        self.assertFalse(_is_skipped_iface("Local Area Connection 2"))
        self.assertTrue(_is_skipped_iface("lo"))
        self.assertTrue(_is_skipped_iface("lo0"))
        self.assertTrue(_is_skipped_iface("Loopback Pseudo-Interface 1"))

        fake_dev = (
            "Inter-|   Receive | Transmit\n"
            " face |bytes packets errs drop fifo frame compressed multicast|bytes packets\n"
            "    lo: 100 1 0 0 0 0 0 0 100 1 0 0 0 0 0 0\n"
            "   lo0: 200 1 0 0 0 0 0 0 200 1 0 0 0 0 0 0\n"
            "Local Area Connection: 4096 10 0 0 0 0 0 0 2048 5 0 0 0 0 0 0\n"
        )
        parsed = parse_proc_net_dev(fake_dev)
        self.assertNotIn("lo", parsed)
        self.assertNotIn("lo0", parsed)
        self.assertEqual(parsed["Local Area Connection"], (4096, 2048))

    def test_r1_unified_process_classifier(self) -> None:
        """Classifier ignores editors/grep arguments while detecting python -m vllm and houdinifx."""
        from rigbay.collectors.dcc import classify_dcc_app
        from rigbay.collectors.gpu import classify_process_tag

        self.assertEqual(classify_process_tag("vim", ["vim", "/tmp/blender_notes.txt"]), "")
        self.assertEqual(classify_dcc_app("vim", ["vim", "/tmp/blender_notes.txt"]), ("", ""))
        self.assertEqual(classify_process_tag("grep", ["grep", "vllm"]), "")
        self.assertEqual(classify_dcc_app("grep", ["grep", "vllm"]), ("", ""))

        self.assertEqual(classify_process_tag("python3", ["python3", "-m", "vllm.entrypoints.openai.api_server"]), "LLM")
        self.assertEqual(classify_process_tag("houdinifx", ["/opt/hfs20.5/bin/houdinifx", "shot.hip"]), "DCC")
        self.assertEqual(
            classify_dcc_app("houdinifx", ["/opt/hfs20.5/bin/houdinifx", "shot.hip"]),
            ("Houdini FX", "SIM/COOK"),
        )

    def test_r1_auto_profile_pause_and_dock_exit_refresh(self) -> None:
        """Manual UI tweaks pause Auto-Profile until toggle_auto_profile(); exiting dock mode refreshes main widgets."""
        app = QApplication.instance() or QApplication([])
        cfg = RigbayConfig(
            show_tray=False,
            kwin_blur=False,
            boot_animation=False,
            design="romulus",
            palette="auto",
            auto_profile=True,
            _ephemeral=True,
        )
        win = RigbayWindow(cfg)
        try:
            win.show()
            app.processEvents()

            win._handle_auto_profile("DCC")
            win._handle_auto_profile("DCC")
            self.assertEqual(win._cfg.active_view, "DCC")

            # Manual UI tweak pauses Auto-Profile override for session
            win.set_design("lcars")
            self.assertTrue(win._auto_profile_paused)
            for _ in range(6):
                win._handle_auto_profile("IDLE")
            self.assertEqual(win._design.id, "lcars")

            # Toggling auto_profile off & back on resets pause
            win.toggle_auto_profile()
            self.assertFalse(win._cfg.auto_profile)
            win.toggle_auto_profile()
            self.assertTrue(win._cfg.auto_profile)
            self.assertFalse(win._auto_profile_paused)

            win._handle_auto_profile("DCC")
            win._handle_auto_profile("DCC")
            self.assertEqual(win._cfg.design, "braun")
            win._cfg.auto_profile = False

            # Entering dock mode skips hidden main-window updates; exiting dock mode refreshes stale telemetry
            win.set_dock_mode(True)
            app.processEvents()
            self.assertFalse(win.isVisible())
            win.set_caution_override(["GPU0 91°C"], "gpu:0")
            win.tick()
            app.processEvents()
            self.assertFalse(win._caution.isVisible())

            win.set_dock_mode(False)
            app.processEvents()
            self.assertTrue(win.isVisible())
            self.assertTrue(win._caution.isVisible())
            win.set_caution_override(None)
        finally:
            win._quitting = True
            win.close()
            app.processEvents()

    def test_r1_cli_session_only_profile_precedence_and_unknown_profile(self) -> None:
        """CLI overrides never overwrite config.json, --profile respects explicit CLI flags, and unknown --profile fails."""
        import json
        import tempfile
        from pathlib import Path
        from unittest.mock import patch

        from rigbay.__main__ import main as cli_main

        app = QApplication.instance() or QApplication([])
        with tempfile.TemporaryDirectory() as td:
            cfg_file = Path(td) / "config.json"
            original = {
                "config_version": 3,
                "design": "romulus",
                "palette": "romulus-crt",
                "opacity": 0.82,
                "window_mode": "top",
                "show_tray": False,
                "kwin_blur": False,
                "boot_animation": False,
            }
            cfg_file.write_text(json.dumps(original, indent=2) + "\n", encoding="utf-8")

            captured_wins: list[RigbayWindow] = []
            orig_show = RigbayWindow.show

            def _capture_show(self_win: RigbayWindow) -> None:
                captured_wins.append(self_win)
                orig_show(self_win)

            def _fake_exec() -> int:
                for w in captured_wins:
                    w.quit_app()
                return 0

            with (
                patch("rigbay.config.config_path", return_value=cfg_file),
                patch("PyQt6.QtWidgets.QApplication", return_value=app) as mock_qapp,
                patch.object(app, "exec", side_effect=_fake_exec),
                patch.object(app, "quit"),
                patch.object(RigbayWindow, "show", _capture_show),
            ):
                mock_qapp.instance.return_value = app
                rc = cli_main(["--design", "nerv", "--opacity", "0.60", "--profile", "LCARS BRIDGE"])

            self.assertEqual(rc, 0)
            self.assertEqual(len(captured_wins), 1)
            win = captured_wins[0]
            self.assertEqual(win._design.id, "nerv")
            self.assertAlmostEqual(win._cfg.opacity, 0.60, places=2)
            # Disk config must retain original values (session-only CLI overrides!)
            on_disk = json.loads(cfg_file.read_text(encoding="utf-8"))
            self.assertEqual(on_disk["design"], "romulus")
            self.assertAlmostEqual(on_disk["opacity"], 0.82, places=2)
            self.assertEqual(on_disk["window_mode"], "top")

            with (
                patch("rigbay.config.config_path", return_value=cfg_file),
                patch("PyQt6.QtWidgets.QApplication", return_value=app),
            ):
                bad_rc = cli_main(["--profile", "NO_SUCH_PROFILE_XYZ"])
            self.assertNotEqual(bad_rc, 0)
            on_disk_after = json.loads(cfg_file.read_text(encoding="utf-8"))
            self.assertEqual(on_disk_after["design"], "romulus")


class TestR2Regressions(unittest.TestCase):
    def test_r2_x11_effects_cardinal_fmt_and_negative_origin_crop(self) -> None:
        """_get_cardinal_prop rejects actual_fmt != 32; grab_x11_root_region clips negative origins cleanly."""
        import ctypes
        from unittest.mock import MagicMock, patch

        from rigbay import x11_effects

        # 1) _get_cardinal_prop format check
        for fmt_val, expected in ((8, None), (16, None), (32, 0x12345678)):
            fake_x11 = MagicMock()
            fake_x11.XInternAtom.return_value = 42
            val_buf = (ctypes.c_ulong * 1)(0x12345678)

            def _fake_get_prop(
                _dpy, _wid, _atom, _off, _len, _del, _req, _at, afmt, nitems, _ba, prop_p, _fv=fmt_val, _vb=val_buf
            ):
                afmt._obj.value = _fv
                nitems._obj.value = 1
                prop_p._obj.value = ctypes.addressof(_vb)
                return 0

            fake_x11.XGetWindowProperty.side_effect = _fake_get_prop
            with patch.dict(x11_effects._ATOM_CACHE, {}, clear=True):
                res = x11_effects._get_cardinal_prop(fake_x11, 1, 100, b"_TEST_ATOM")
            self.assertEqual(res, expected)
            fake_x11.XFree.assert_called_once()

        # 2) grab_x11_root_region clips negative-origin coordinates to root bounds
        fake_x11 = MagicMock()
        fake_x11.XDefaultScreen.return_value = 0
        fake_x11.XRootWindow.return_value = 1

        def _fake_attrs(_dpy, _win, attrs_ptr):
            attrs_ptr._obj.width = 1920
            attrs_ptr._obj.height = 1080
            return 1

        fake_x11.XGetWindowAttributes.side_effect = _fake_attrs
        fake_x11.XGetImage.return_value = None
        with (
            patch.object(x11_effects, "_load_x11", return_value=fake_x11),
            patch.object(x11_effects, "_get_cached_display", return_value=123),
        ):
            self.assertIsNone(x11_effects.grab_x11_root_region(-10, -20, 100, 120))
            fake_x11.XGetImage.assert_called_once()
            call_args = fake_x11.XGetImage.call_args[0]
            self.assertEqual((call_args[2], call_args[3], call_args[4], call_args[5]), (0, 0, 90, 100))

            fake_x11.XGetImage.reset_mock()
            self.assertIsNone(x11_effects.grab_x11_root_region(-200, -200, 50, 50))
            fake_x11.XGetImage.assert_not_called()

    def test_r2_dcc_links_64core_and_cache_thread_restart(self) -> None:
        """Intermediate link checks respect symlinked allowed root; 64-core single-thread games kept; cache thread restarts."""
        import os
        import tempfile
        from pathlib import Path
        from types import SimpleNamespace
        from unittest.mock import patch

        from rigbay.collectors.dcc import (
            ProcessDccCollector,
            _has_intermediate_link_under_root,
            discover_dcc_cache_paths,
        )

        with tempfile.TemporaryDirectory() as td:
            base = Path(td)
            real_root = base / "real_root"
            sub = real_root / "nuke_cache"
            sub.mkdir(parents=True)
            sym_root = base / "sym_root"
            sym_root.symlink_to(real_root)

            # Allowed root reached via symlinked parent must NOT false-positive
            allowed = [Path(os.path.realpath(real_root))]
            self.assertFalse(_has_intermediate_link_under_root(sym_root / "nuke_cache", allowed))

            # Intermediate symlink strictly UNDER allowed root MUST be rejected
            link_sub = real_root / "evil_link"
            outside = base / "outside"
            outside.mkdir()
            link_sub.symlink_to(outside)
            self.assertTrue(_has_intermediate_link_under_root(link_sub / "leaf", allowed))

            # discover_dcc_cache_paths passes un-resolved path to safe_rm_command (catching link_sub)
            nested = link_sub / "nuke_sub"
            nested.mkdir()
            with (
                patch.dict(os.environ, {"NUKE_DISK_CACHE": str(nested)}, clear=False),
                patch("rigbay.collectors.dcc._allowed_cache_roots", return_value=allowed),
            ):
                found = discover_dcc_cache_paths()
                self.assertEqual([f for f in found if f[0] == "NUKE" and str(outside) in f[2]], [])

        # 64-core single-core game (100% raw / 64 = 1.56% normalized) must NOT be dropped
        class _FakeGameProc:
            def __init__(self) -> None:
                self.info = {
                    "pid": 4242,
                    "name": "cs2",
                    "memory_info": SimpleNamespace(rss=10 * 1024 * 1024),
                    "cpu_percent": 100.0,
                }

            def cmdline(self) -> list[str]:
                return ["/home/u/.steam/steamapps/common/Counter-Strike/cs2"]

            def create_time(self) -> float:
                return 100.0

        pc64 = ProcessDccCollector(poll_interval_s=2.0, scan_caches=False, auto_start=False)
        pc64._cpu_cores = 64
        with patch("rigbay.collectors.dcc.psutil.process_iter", return_value=[_FakeGameProc()]):
            snap = pc64.sample(gpus=[], llm=None, force=True)
        self.assertEqual(snap.workload_mode, "GAME")
        self.assertTrue(any(e.pid == 4242 for e in snap.top_cpu))

        # ProcessDccCollector.start() restarts _cache_thread after stop()
        with patch("rigbay.collectors.dcc.discover_dcc_cache_paths", return_value=[]):
            pc_re = ProcessDccCollector(poll_interval_s=2.0, scan_caches=True, auto_start=True)
            try:
                self.assertIsNotNone(pc_re._cache_thread)
                assert pc_re._cache_thread is not None
                self.assertTrue(pc_re._cache_thread.is_alive())
                pc_re.stop()
                self.assertFalse(pc_re._cache_thread.is_alive())
                pc_re.start()
                self.assertIsNotNone(pc_re._cache_thread)
                self.assertTrue(pc_re._cache_thread.is_alive())
            finally:
                pc_re.stop()

    def test_r2_system_removed_dataclasses_lhm_fahrenheit_backoff_and_non_composite_nvme(self) -> None:
        """ProcessBrief/WorkloadBadge removed; LHM converts °F and backs off; non-Composite NVMe hwmon exposed."""
        import os
        import tempfile
        from pathlib import Path
        from unittest.mock import patch

        from rigbay import collectors
        from rigbay.collectors.system import (
            SystemCollector,
            _HwmonCache,
            _WinLhmReader,
            parse_librehardwaremonitor_json,
        )

        self.assertFalse(hasattr(collectors, "ProcessBrief"))
        self.assertFalse(hasattr(collectors, "WorkloadBadge"))
        sc = SystemCollector()
        self.assertEqual(sc.sample([]).top_processes, [])

        # LHM °F -> °C conversion (140.0 °F == 60.0 °C)
        lhm_f = {
            "Children": [
                {
                    "Text": "AMD Ryzen",
                    "ImageURL": "images_icon/cpu.png",
                    "Children": [
                        {"Text": "Temperatures", "Children": [{"Text": "Core (Tctl/Tdie)", "Value": "140.0 °F"}]}
                    ],
                }
            ]
        }
        temps, _, _ = parse_librehardwaremonitor_json(lhm_f)
        self.assertEqual(len(temps), 1)
        self.assertAlmostEqual(temps[0].temp_c, 60.0, places=1)

        # _WinLhmReader transient timeout keeps cache for 2 failures, clears on 3rd, and backs off
        reader = _WinLhmReader("http://127.0.0.1:1/data.json")
        reader._cached = (list(temps), [], {})
        with patch.object(reader._opener, "open", side_effect=OSError("timeout")):
            wait_vals: list[float] = []

            def _stop_after_three(w):
                wait_vals.append(w)
                if len(wait_vals) >= 3:
                    reader._stop_ev.set()

            with patch.object(reader._wake_ev, "wait", side_effect=_stop_after_three):
                reader._loop()
        self.assertEqual(wait_vals, [2.0, 5.0, 15.0])
        self.assertEqual(reader._cached, ([], [], {}))

        # Non-"Composite" NVMe hwmon temp1_input is still exposed
        with tempfile.TemporaryDirectory() as td:
            hw = Path(td) / "hwmon0"
            dev_dir = Path(td) / "nvme0"
            dev_dir.mkdir()
            hw.mkdir()
            (hw / "name").write_text("nvme\n", encoding="utf-8")
            os.symlink(dev_dir, hw / "device")
            (hw / "temp1_input").write_text("47500\n", encoding="utf-8")
            (hw / "temp1_label").write_text("Sensor 1\n", encoding="utf-8")

            cache = _HwmonCache()
            with patch("rigbay.collectors.system.glob.glob", side_effect=lambda p: [str(hw)] if "hwmon*" in p else ([str(hw / "temp1_input")] if "temp*_input" in p else [])):
                t_list, _f, nv = cache.sample()
            self.assertIn("nvme0", nv)
            self.assertAlmostEqual(nv["nvme0"], 47.5, places=1)
            self.assertTrue(any(t.category == "nvme" and t.device_key == "nvme0" for t in t_list))

    def test_r2_llm_models_backoff_llama_server_skip_and_listen_eq(self) -> None:
        """LlmCollector backs off failed /v1/models, skips llama-swap probes for llama-server, parses --listen=host:port."""
        from unittest.mock import patch

        from rigbay.collectors.llm import LlmCollector, _discover_llm_ports_from_proc

        # 1) /v1/models failure backoff
        col = LlmCollector(auto_start=False)
        prom_worker = 'vllm:num_requests_running{model_name="default"} 1.0\n'
        calls: list[str] = []

        def _fake_get(url, timeout=0.35):
            calls.append(url)
            return 500, ""

        with patch.object(col, "_http_get", side_effect=_fake_get):
            col._compute_metrics_from_prom(prom_worker, "127.0.0.1:8000", "http://127.0.0.1:8000")
            col._compute_metrics_from_prom(prom_worker, "127.0.0.1:8000", "http://127.0.0.1:8000")
        self.assertEqual(calls.count("http://127.0.0.1:8000/v1/models"), 1)

        # 2) --listen=host:port parsing
        fake_psutil_proc = type(
            "_P",
            (),
            {"info": {"cmdline": ["/usr/local/bin/llama-server", "--listen=127.0.0.1:8085", "-m", "qwen3-coder.gguf"]}},
        )()
        with (
            patch("rigbay.collectors.llm.Path.exists", return_value=False),
            patch("psutil.process_iter", return_value=[fake_psutil_proc]),
        ):
            ports = _discover_llm_ports_from_proc()
        self.assertIn((8085, "llama.cpp", "qwen3-coder"), ports)

        # 3) llama-server:8080 skips bogus llama-swap probes
        col2 = LlmCollector(auto_start=False)
        col2._last_discovery_ts = 1e12
        col2._discovered_ports = [(8080, "llama.cpp", "qwen")]
        probed_urls: list[str] = []
        llama_prom = "llamacpp:tokens_predicted_total 42.0\nllamacpp:requests_processing 1.0\n"

        def _fake_probe_get(url, timeout=0.35):
            probed_urls.append(url)
            if url == "http://127.0.0.1:8080/metrics":
                return 200, llama_prom
            return 404, ""

        with patch.object(col2, "_http_get", side_effect=_fake_probe_get):
            m = col2.probe_once()
        self.assertTrue(m.active)
        self.assertEqual(m.engine, "llama.cpp")
        self.assertNotIn("http://127.0.0.1:8080/upstream/worker/metrics", probed_urls)
        self.assertNotIn("http://127.0.0.1:8080/running", probed_urls)

    def test_r2_gpu_nvml_partial_init_shutdown_and_amd_power1_input(self) -> None:
        """NVML partial init calls nvmlShutdown(); AMD power1_average=='0' falls back to power1_input."""
        import tempfile
        from pathlib import Path
        from unittest.mock import MagicMock, patch

        from rigbay.collectors.gpu import GpuCollector

        fake_lib = MagicMock()
        fake_lib.nvmlInit_v2.return_value = 0
        fake_lib.nvmlDeviceGetCount_v2.return_value = 999  # fail after init

        with (
            patch("rigbay.collectors.gpu.sys.platform", "linux"),
            patch("rigbay.collectors.gpu.ctypes.CDLL", return_value=fake_lib),
            patch("rigbay.collectors.gpu.shutil.which", return_value=None),
        ):
            gc = GpuCollector()
            gc.close()
        self.assertGreaterEqual(fake_lib.nvmlShutdown.call_count, 1)

        with tempfile.TemporaryDirectory() as td:
            card = Path(td) / "card0"
            dev = card / "device"
            hw = dev / "hwmon" / "hwmon0"
            hw.mkdir(parents=True)
            (dev / "vendor").write_text("0x1002\n", encoding="utf-8")
            (dev / "mem_info_vram_total").write_text(str(8 * 1024**3), encoding="utf-8")
            (dev / "mem_info_vram_used").write_text(str(1 * 1024**3), encoding="utf-8")
            (hw / "power1_average").write_text("0\n", encoding="utf-8")
            (hw / "power1_input").write_text("42500000\n", encoding="utf-8")

            gpus = GpuCollector._sample_amd_sysfs(card_dirs=[str(card)])
        self.assertEqual(len(gpus), 1)
        self.assertAlmostEqual(gpus[0].power_w or 0.0, 42.5, places=1)

    def test_r2_network_ipv6_and_fresh_boot_service_discovery(self) -> None:
        """Real IPv6 decoding and fresh-boot (< 4s monotonic) service discovery both work."""
        from unittest.mock import patch

        from rigbay.collectors.network import NetworkCollector, parse_proc_net_tcp

        v6 = (
            "  sl  local_address                         remote_address                        st\n"
            "   0: 00000000000000000000000001000000:1F90 00000000000000000000000000000000:0000 0A\n"
            "   1: 000080FE000000000000000001000000:1F91 00000000000000000000000000000000:0000 0A\n"
            "   2: FE800000000000000000000001000000:1F92 00000000000000000000000000000000:0000 0A\n"
        )
        by_port = dict(parse_proc_net_tcp(v6, ipv6=True))
        self.assertEqual(by_port[8080], "::1")
        self.assertEqual(by_port[8081], "fe80::1")
        self.assertEqual(by_port[8082], "0:80fe::1")

        # Fresh boot monotonic < 4.0s must not skip initial service discovery
        with (
            patch("rigbay.collectors.network.time.monotonic", return_value=1.2),
            patch("rigbay.collectors.network.sys.platform", "linux"),
            patch("rigbay.collectors.network._read_linux_sockets", return_value=[(8000, "127.0.0.1")]),
        ):
            nc = NetworkCollector()
            svcs = nc._sample_services()
        self.assertTrue(any(s.port == 8000 for s in svcs))

    def test_r2_packages_zero_bytes_scoop_junction_and_cancellable_reap(self) -> None:
        """_parse_human_size_kb('0 B')==0; Scoop detects reparse junctions; _run_cmd_cancellable reaps on cancel."""
        import subprocess
        import tempfile
        import threading
        from pathlib import Path
        from unittest.mock import MagicMock, patch

        from rigbay.collectors.packages import PackageCollector, _parse_human_size_kb, _run_cmd_cancellable

        self.assertEqual(_parse_human_size_kb("0 B"), 0)

        with tempfile.TemporaryDirectory() as td:
            home = Path(td)
            cur = home / "scoop" / "apps" / "ripgrep" / "current"
            cur.parent.mkdir(parents=True)
            cur.mkdir()
            with (
                patch("rigbay.collectors.packages.Path.home", return_value=home),
                patch.object(Path, "is_symlink", return_value=False),
                patch("rigbay.collectors.packages._is_link_or_reparse", return_value=True),
                patch("rigbay.collectors.packages.os.path.realpath", return_value=str(cur.parent / "14.1.0")),
            ):
                entries = PackageCollector._collect_scoop()
            self.assertEqual(len(entries), 1)
            self.assertEqual(entries[0].name, "ripgrep")
            self.assertEqual(entries[0].version, "14.1.0")

        fake_proc = MagicMock()
        fake_proc.poll.side_effect = [None, None, 0]
        fake_proc.communicate.side_effect = subprocess.TimeoutExpired(cmd="slow", timeout=0.08)
        fake_proc.wait.return_value = 0
        fake_proc.stdout = MagicMock()
        cancel = threading.Event()
        with patch("rigbay.collectors.packages.subprocess.Popen", return_value=fake_proc):
            def _cancel_communicate(timeout=0.08):
                cancel.set()
                raise subprocess.TimeoutExpired(cmd="slow", timeout=timeout)

            fake_proc.communicate.side_effect = _cancel_communicate
            rc, out = _run_cmd_cancellable(["slow"], timeout=2.0, cancel=cancel)
        self.assertEqual((rc, out), (-1, ""))
        fake_proc.terminate.assert_called()
        fake_proc.wait.assert_called()

    def test_r2_storage_mounts_bg_dir_size_root_multi_reclaim_and_bpo_kernel(self) -> None:
        """StorageCollector closes cleanly; _dir_size_fast scans SKIP_ROOT_DIRS root; multi-path reclaim covers all; ~bpo sorts older."""
        import tempfile
        import threading
        from pathlib import Path
        from unittest.mock import patch

        from rigbay.collectors.storage import (
            DiskUsageScanner,
            StorageCollector,
            _dir_size_fast,
            detect_old_kernels_from_dpkg_status,
        )

        sc = StorageCollector()
        try:
            sc.wait_initial(0.6)
            snap = sc.sample()
            self.assertIsInstance(snap.mounts, list)
        finally:
            sc.close()
        self.assertIsNone(sc._mount_thread)

        with tempfile.TemporaryDirectory() as td:
            root = Path(td)
            (root / "blob.bin").write_bytes(b"a" * 8192)
            with patch("rigbay.collectors.storage.SKIP_ROOT_DIRS", {str(root)}):
                sz, _ = _dir_size_fast(str(root), threading.Event())
            self.assertGreaterEqual(sz, 8192)

        with tempfile.TemporaryDirectory() as td1, tempfile.TemporaryDirectory() as td2, tempfile.TemporaryDirectory() as td_home:
            p1, p2 = Path(td1), Path(td2)
            (p1 / "a.bin").write_bytes(b"x" * (1024 * 1024 + 64))
            (p2 / "b.bin").write_bytes(b"y" * (1024 * 1024 + 64))
            with (
                patch("rigbay.collectors.storage.sys.platform", "linux"),
                patch("rigbay.collectors.storage.Path.home", return_value=Path(td_home)),
                patch(
                    "rigbay.collectors.dcc.safe_glob_dirs",
                    side_effect=lambda r, pat: [str(p1), str(p2)] if (r == "/tmp" and pat == "nuke*") else [],
                ),
            ):
                items = DiskUsageScanner.scan_reclaimable(threading.Event())
            nuke_item = next((it for it in items if it.label == "Nuke Disk Cache"), None)
            self.assertIsNotNone(nuke_item)
            assert nuke_item is not None
            self.assertIn(str(p1.resolve()), nuke_item.command)
            self.assertIn(str(p2.resolve()), nuke_item.command)

        bpo_dpkg = (
            "Package: linux-image-6.12.10~bpo12+1-amd64\nStatus: install ok installed\nInstalled-Size: 20000\n\n"
            "Package: linux-image-6.12.10-amd64\nStatus: install ok installed\nInstalled-Size: 20000\n\n"
        )
        old_vers, _ = detect_old_kernels_from_dpkg_status(bpo_dpkg, "6.12.10-amd64")
        self.assertEqual(old_vers, ["6.12.10~bpo12+1-amd64"])

    def test_r2_hardware_theme_and_platform_os(self) -> None:
        """nvme_count detects model name; Apple Silicon enables LLM preset; multi-battery aggregates; contrast & open_url guards."""
        import tempfile
        from pathlib import Path
        from unittest.mock import MagicMock, patch

        from rigbay.collectors.gpu import GpuMetrics
        from rigbay.collectors.storage import DiskIoMetrics, StorageSnapshot
        from rigbay.collectors.system import CpuMetrics, MemoryMetrics, SystemSnapshot
        from rigbay.hardware import probe_hardware, read_linux_battery_summary
        from rigbay.platform_os import open_url
        from rigbay.theme import build_stylesheet, get_design, get_theme

        # nvme_count on model + Apple Silicon unified-memory LLM preset
        fake_gc = MagicMock()
        fake_gc.sample.return_value = [GpuMetrics(index=0, name="Apple M3 Pro", short_name="M3 Pro", vram_total_mib=8192.0)]
        fake_sc = MagicMock()
        fake_sc.sample.return_value = SystemSnapshot(
            hostname="macbook",
            kernel="macOS 15",
            uptime_s=100.0,
            cpu=CpuMetrics("Apple M3 Pro", 10.0, [10.0], 3.5, 4.0, None, None, 0.5, 0.4, 0.3, 12, 12),
            memory=MemoryMetrics(32.0, 12.0, 20.0, 10.0, 8.0, 1.0, 0.0, 0.0, 0.0),
        )
        fake_stc = MagicMock()
        fake_stc.sample.return_value = StorageSnapshot(
            disks=[DiskIoMetrics(device="PhysicalDrive0", model="WD_BLACK SN850X NVMe", size_gib=1000.0)]
        )
        fake_nc = MagicMock()
        fake_nc.sample.return_value = MagicMock(interfaces=[], services=[])
        with (
            patch("rigbay.hardware.IS_MACOS", True),
            patch("rigbay.hardware.IS_LINUX", False),
            patch("rigbay.hardware._detect_battery", return_value=True),
        ):
            prof = probe_hardware(gpu_col=fake_gc, sys_col=fake_sc, sto_col=fake_stc, net_col=fake_nc)
        self.assertEqual(prof.nvme_count, 1)
        self.assertIn("LLM", prof.preset_views)

        # Multi-battery aggregation
        with tempfile.TemporaryDirectory() as td:
            b0 = Path(td) / "BAT0"
            b1 = Path(td) / "BAT1"
            b0.mkdir()
            b1.mkdir()
            (b0 / "capacity").write_text("80\n", encoding="utf-8")
            (b0 / "energy_full").write_text("60000000\n", encoding="utf-8")
            (b0 / "status").write_text("Discharging\n", encoding="utf-8")
            (b1 / "capacity").write_text("40\n", encoding="utf-8")
            (b1 / "energy_full").write_text("20000000\n", encoding="utf-8")
            (b1 / "status").write_text("Charging\n", encoding="utf-8")
            res = read_linux_battery_summary(str(Path(td) / "BAT*"))
        self.assertIsNotNone(res)
        assert res is not None
        self.assertAlmostEqual(res[1], 70.0, places=1)
        self.assertEqual(res[2], "CHARGING")

        # Dark vs bright --accent luminance contrast
        qss_dark = build_stylesheet(get_theme("romulus-crt", accent_override="#112233"), get_design("romulus"))
        qss_light = build_stylesheet(get_theme("romulus-crt", accent_override="#52ffa8"), get_design("romulus"))
        self.assertIn("color: #f5f7fa;", qss_dark)
        self.assertIn("color: #050806;", qss_light)

        # open_url rejects missing hostname, whitespace, and control chars
        self.assertFalse(open_url("http:///etc/passwd"))
        self.assertFalse(open_url("http://127.0.0.1 /foo"))
        self.assertFalse(open_url("http://127.0.0.1/\x07"))

    def test_r2_ui_repaint_gating_lifecycle_profile_opacity_mode_and_clamping(self) -> None:
        """Idle repaint gating, quit_app geometry guard, auto_fit height preservation, profile opacity_mode, pipboy_ticks, bounds checks, and clamping."""
        import tempfile
        from pathlib import Path
        from unittest.mock import patch

        from PyQt6.QtCore import QPointF, Qt
        from PyQt6.QtGui import QMouseEvent
        from PyQt6.QtWidgets import QApplication, QWidget

        from rigbay.collectors.storage import DirEntryUsage, ReclaimItem
        from rigbay.theme import DESIGNS, get_theme
        from rigbay.ui.dock_bar import EdgeDockBar
        from rigbay.ui.modules import _MountRow, _ReclaimRow, _UsageRow
        from rigbay.ui.widgets import CommandPaletteOverlay, PhosphorScope, SegmentedMemBar, TerminalCursor

        app = QApplication.instance() or QApplication([])
        pal = get_theme("romulus-crt")

        # 1) Idle repaint gating
        cur = TerminalCursor(pal)
        self.assertFalse(cur.step_animation(0.03, 0.0))  # stays 1.0 -> no repaint
        self.assertTrue(cur.step_animation(0.03, 1.0))   # dims to 0.12 -> repaints
        self.assertFalse(cur.step_animation(0.001, 1.001))  # stays 0.12 -> no repaint
        cur.deleteLater()

        scope = PhosphorScope(pal)
        scope.push(50.0)
        for _ in range(10):
            scope.step_animation(0.5, 0.1)
        self.assertFalse(scope.step_animation(0.03, 0.2))
        scope.set_hover_index(0)
        self.assertTrue(scope.step_animation(0.03, 0.3))
        scope.deleteLater()

        bar = EdgeDockBar(pal, DESIGNS["eink"], Qt.WindowType.FramelessWindowHint)
        prev_beam = bar._beam_pos
        bar.step_animation(0.05, 1.0)
        self.assertEqual(bar._beam_pos, prev_beam)
        bar.deleteLater()

        # 2) SegmentedMemBar pipboy_ticks paints cleanly
        mbar = SegmentedMemBar(pal, height=10, bar_style="pipboy_ticks")
        mbar.resize(240, 12)
        mbar.set_values(55.0, 20.0, animate=False)
        self.assertFalse(mbar.grab().isNull())
        mbar.deleteLater()

        # 3) Click-drag-out bounds check on rows
        out_pt = QPointF(999.0, 999.0)
        rel_ev = QMouseEvent(
            QMouseEvent.Type.MouseButtonRelease,
            out_pt,
            out_pt,
            Qt.MouseButton.LeftButton,
            Qt.MouseButton.NoButton,
            Qt.KeyboardModifier.NoModifier,
        )
        press_ev = QMouseEvent(
            QMouseEvent.Type.MouseButtonPress,
            QPointF(2.0, 2.0),
            QPointF(2.0, 2.0),
            Qt.MouseButton.LeftButton,
            Qt.MouseButton.LeftButton,
            Qt.KeyboardModifier.NoModifier,
        )
        mrow = _MountRow(pal)
        mrow.resize(200, 30)
        m_hits: list[str] = []
        mrow.clicked.connect(m_hits.append)
        mrow.mousePressEvent(press_ev)
        mrow.mouseReleaseEvent(rel_ev)
        self.assertEqual(m_hits, [])
        mrow.deleteLater()

        urow = _UsageRow(DirEntryUsage("d", "/tmp/d", 1024, True), 1024, 1024, pal)
        urow.resize(200, 24)
        u_hits: list[str] = []
        urow.drill_requested.connect(u_hits.append)
        urow.mousePressEvent(press_ev)
        urow.mouseReleaseEvent(rel_ev)
        self.assertEqual(u_hits, [])
        urow.deleteLater()

        rrow = _ReclaimRow(ReclaimItem("c", "CACHE", 1024, "d", "echo hi"), 1024, pal)
        rrow.resize(200, 24)
        r_hits: list[str] = []
        rrow.command_copied.connect(r_hits.append)
        rrow.mousePressEvent(press_ev)
        rrow.mouseReleaseEvent(rel_ev)
        self.assertEqual(r_hits, [])
        rrow.deleteLater()

        # 4) CommandPaletteOverlay clamps cleanly on short parent window
        short_host = QWidget()
        short_host.resize(400, 180)
        ov = CommandPaletteOverlay(pal, short_host)
        ov.set_commands([("design:romulus", "Romulus", "romulus")])
        ov.open_palette()
        self.assertLessEqual(ov.y() + ov.height(), short_host.height() - 6)
        short_host.deleteLater()

        # 5) quit_app skips minimized/never-shown coords, auto_fit preserves cfg.height, save_custom_profile preserves opacity_mode
        with tempfile.TemporaryDirectory() as td:
            cfg_p = Path(td) / "cfg.json"
            cfg = RigbayConfig(
                show_tray=False,
                kwin_blur=False,
                boot_animation=False,
                x=111,
                y=222,
                height=777,
                auto_fit=True,
                opacity_mode="window",
                opacity=0.66,
            )
            win = RigbayWindow(cfg)
            try:
                # auto_fit height change does NOT overwrite cfg.height
                win._in_auto_fit = True
                win.resize(win.width(), 420)
                win._in_auto_fit = False
                self.assertEqual(win._cfg.height, 777)

                # save_custom_profile persists opacity_mode
                win.save_custom_profile("OPS")
                self.assertEqual(win._cfg.profiles["OPS"]["opacity_mode"], "window")
                cfg.save(cfg_p)
                loaded = RigbayConfig.load(cfg_p)
                self.assertEqual(loaded.profiles["OPS"]["opacity_mode"], "window")

                # quit_app() on never-shown window must NOT overwrite (111, 222)
                win._was_ever_shown = False
                win.move(900, 900)
                with (
                    patch.object(win._cfg, "save") as save_mock,
                    patch.object(app, "quit"),
                ):
                    win.quit_app()
                self.assertEqual((win._cfg.x, win._cfg.y), (111, 222))
                save_mock.assert_called_once()
            finally:
                win._quitting = True
                win.close()
                app.processEvents()


class TestR3R4Regressions(unittest.TestCase):
    def test_r3_non_circular_imports_dcc_and_storage_via_fs_safety(self) -> None:
        """rigbay.collectors.dcc and rigbay.collectors.storage import cleanly in either order via fs_safety."""
        import subprocess
        import sys
        from pathlib import Path

        repo_root = str(Path(__file__).resolve().parent.parent)
        for stmt in (
            "import rigbay.collectors.dcc, rigbay.collectors.storage, rigbay.collectors.fs_safety; "
            "assert rigbay.collectors.dcc.safe_glob_dirs is rigbay.collectors.fs_safety.safe_glob_dirs; "
            "assert rigbay.collectors.dcc._dir_size_fast is rigbay.collectors.fs_safety._dir_size_fast; "
            "assert rigbay.collectors.storage.safe_rm_command is rigbay.collectors.fs_safety.safe_rm_command",
            "import rigbay.collectors.storage, rigbay.collectors.dcc, rigbay.collectors.fs_safety; "
            "assert rigbay.collectors.dcc.safe_glob_dirs is rigbay.collectors.fs_safety.safe_glob_dirs; "
            "assert rigbay.collectors.dcc._dir_size_fast is rigbay.collectors.fs_safety._dir_size_fast; "
            "assert rigbay.collectors.storage.safe_rm_command is rigbay.collectors.fs_safety.safe_rm_command",
        ):
            proc = subprocess.run(
                [sys.executable, "-c", stmt],
                cwd=repo_root,
                capture_output=True,
                text=True,
                timeout=10,
                check=False,
            )
            self.assertEqual(proc.returncode, 0, proc.stderr)

    def test_r3_unified_alert_thresholds_and_propagation(self) -> None:
        """RigbayConfig.thresholds() builds AlertThresholds and propagates to hero, dock_bar, and module bodies."""
        from rigbay.collectors.system import CpuMetrics, MemoryMetrics, SystemSnapshot
        from rigbay.config import AlertThresholds
        from rigbay.theme import get_theme
        from rigbay.ui.modules import MemoryModuleBody

        app = QApplication.instance() or QApplication([])
        cfg = RigbayConfig(
            show_tray=False,
            kwin_blur=False,
            boot_animation=False,
            warn_gpu_temp_c=71.0,
            warn_cpu_temp_c=73.0,
            warn_vram_pct=81.0,
            warn_nvme_temp_c=56.0,
            warn_ram_avail_gib=12.0,
            _ephemeral=True,
        )
        thr = cfg.thresholds()
        self.assertEqual(thr, AlertThresholds(71.0, 73.0, 81.0, 56.0, 12.0))

        win = RigbayWindow(cfg)
        try:
            self.assertEqual(win._dock_bar._thresholds, thr)
            self.assertEqual(win._hero._thresholds, thr)
            if win._cpu_body is not None:
                self.assertEqual(win._cpu_body._thresholds, thr)
            if win._thermals_body is not None:
                self.assertEqual(win._thermals_body._thresholds, thr)
            if win._memory_body is not None:
                self.assertEqual(win._memory_body._thresholds, thr)
            if win._storage_body is not None:
                self.assertEqual(win._storage_body._thresholds, thr)
            for gb in win._gpu_bodies.values():
                self.assertEqual(gb._thresholds, thr)
        finally:
            win._quitting = True
            win.close()
            app.processEvents()

        # Verify custom AlertThresholds drives MemoryModuleBody alert behavior
        pal = get_theme("romulus-crt")
        mem_body = MemoryModuleBody(pal, thresholds=AlertThresholds(ram_avail_gib=12.0))
        try:
            snap = SystemSnapshot(
                hostname="host",
                kernel="6.12",
                uptime_s=100.0,
                cpu=CpuMetrics("CPU", 10.0, [10.0], 3.0, 4.0, 45.0, None, 0.1, 0.1, 0.1, 4, 8),
                memory=MemoryMetrics(100.0, 90.0, 10.0, 8.0, 4.0, 0.5, 0.0, 0.0, 0.0),
            )
            _summary, alert = mem_body.update_memory(snap, animate=False)
            self.assertEqual(alert, pal.hot)
        finally:
            mem_body.deleteLater()

    def test_r3_unified_desktop_entry_two_pass_quoting_and_cli(self) -> None:
        """generate_desktop_entry and python3 -m rigbay.desktop --print-desktop escape spaces and % -> %%."""
        import subprocess
        import sys
        from pathlib import Path

        from rigbay.desktop import _quote_desktop_arg, generate_desktop_entry

        self.assertEqual(_quote_desktop_arg("/usr/bin/rigbay"), "/usr/bin/rigbay")
        self.assertEqual(_quote_desktop_arg("/opt/My Rigbay/%U/rigbay"), '"/opt/My Rigbay/%%U/rigbay"')
        entry = generate_desktop_entry(_quote_desktop_arg("/opt/My Rigbay/%f/rigbay"))
        self.assertIn("[Desktop Entry]", entry)
        self.assertIn('Exec="/opt/My Rigbay/%%f/rigbay"', entry)

        repo_root = str(Path(__file__).resolve().parent.parent)
        proc = subprocess.run(
            [sys.executable, "-m", "rigbay.desktop", "--print-desktop", "/opt/My Rigbay/bin%1/rigbay"],
            cwd=repo_root,
            capture_output=True,
            text=True,
            timeout=10,
            check=False,
        )
        self.assertEqual(proc.returncode, 0, proc.stderr)
        self.assertIn("[Desktop Entry]", proc.stdout)
        self.assertIn('Exec="/opt/My Rigbay/bin%%1/rigbay"', proc.stdout)

    def test_r3_no_workstation_specific_hardcodes_in_rigbay(self) -> None:
        """Zero occurrences of the 5 workstation-specific hardcodes remain in rigbay/ production code."""
        from pathlib import Path

        rigbay_dir = Path(__file__).resolve().parent.parent / "rigbay"
        banned = ("990 PRO", "Blackwell Max-Q", "/var/lib/llm-stack", "houdini20.5", "~/repos")
        hits: list[str] = []
        for py_file in sorted(rigbay_dir.rglob("*.py")):
            text = py_file.read_text(encoding="utf-8", errors="ignore")
            for needle in banned:
                if needle in text:
                    hits.append(f"{py_file.relative_to(rigbay_dir)}: {needle}")
        self.assertEqual(hits, [], f"Found workstation hardcodes in rigbay/: {hits}")

    def test_r3_backwards_compatible_split_ui_reexports(self) -> None:
        """All contracted symbols remain importable from rigbay.ui.widgets, modules, and main_window."""
        from rigbay.ui import main_window, modules, widgets

        for sym in (
            "set_style_cached",
            "mono_font",
            "fmt_bytes",
            "fmt_kb",
            "StatusTag",
            "TerminalCursor",
            "HeartbeatOscilloscope",
            "AnalogTachDial",
            "draw_dot_matrix_text",
            "CautionBanner",
            "SessionPeakStrip",
            "CommandPaletteOverlay",
            "HelpOverlay",
            "DesignHeroBanner",
            "OpacityBar",
            "_SectionHeaderBar",
            "TerminalSection",
            "PhosphorBar",
            "SegmentedMemBar",
            "PhosphorScope",
            "SpectrumEqualizer",
            "HtopCoreMatrix",
        ):
            self.assertTrue(hasattr(widgets, sym), f"Missing {sym} on rigbay.ui.widgets")

        for sym in (
            "GpuModuleBody",
            "CpuModuleBody",
            "ThermalsModuleBody",
            "MemoryModuleBody",
            "BatteryModuleBody",
            "StorageIoModuleBody",
            "NetworkModuleBody",
            "_ProcRow",
            "TopProcessesDccModuleBody",
            "_UsageRow",
            "_ReclaimRow",
            "DiskBreakdownModuleBody",
            "PackagesModuleBody",
            "_DETACHED_WORKERS",
            "_retire_qthread",
        ):
            self.assertTrue(hasattr(modules, sym), f"Missing {sym} on rigbay.ui.modules")

        for sym in (
            "RigbayWindow",
            "LHM_RELEASES_URL",
            "_flags_for_mode",
            "_format_uptime",
            "_make_tray_icon",
            "_CrtBootOverlay",
        ):
            self.assertTrue(hasattr(main_window, sym), f"Missing {sym} on rigbay.ui.main_window")

    def test_r4_gate2_hardening_regressions(self) -> None:
        """Verify backup 0600 mode, CLI --view height/mid-session preservation, in-place label restyling, and collector fixes."""
        import json
        import os
        import stat
        import sys
        import tempfile
        from pathlib import Path
        from unittest.mock import patch

        from PyQt6.QtWidgets import QApplication

        from rigbay import __main__ as rigbay_main
        from rigbay.collectors.dcc import ProcessDccCollector
        from rigbay.collectors.network import ListeningService, NetworkSnapshot
        from rigbay.collectors.storage import _linux_reclaim_buckets
        from rigbay.collectors.system import CpuMetrics, MemoryMetrics, SystemSnapshot, TempReading
        from rigbay.config import RigbayConfig
        from rigbay.theme import get_design, get_theme
        from rigbay.ui.main_window import RigbayWindow
        from rigbay.ui.modules import GpuModuleBody, MemoryModuleBody, NetworkModuleBody, ThermalsModuleBody

        app = QApplication.instance() or QApplication([])

        # 1) Backup files created from 0644 hostile config must be 0600 on POSIX
        with tempfile.TemporaryDirectory() as td:
            cfg_p = Path(td) / "config.json"
            cfg_p.write_text('{"config_version": 3, "width": 99999, "llm_api_key": "sk-secret"}\n', encoding="utf-8")
            os.chmod(cfg_p, 0o644)
            RigbayConfig.load(cfg_p)
            baks = list(Path(td).glob("config.repaired-*.bak"))
            self.assertTrue(baks, "Expected .repaired-*.bak file")
            if sys.platform != "win32":
                self.assertEqual(stat.S_IMODE(baks[0].stat().st_mode), 0o600)

        # 2) CLI --view MINI + mid-session save + quit_app preserves disk height and CLI-overridden fields
        with tempfile.TemporaryDirectory() as td:
            cfg_p = Path(td) / "config.json"
            base_cfg = RigbayConfig(
                show_tray=False,
                kwin_blur=False,
                boot_animation=False,
                animations=False,
                auto_fit=True,
                design="romulus",
                palette="romulus-crt",
                active_view="ALL",
                height=860,
            )
            base_cfg.save(cfg_p)
            args = rigbay_main.parse_args(["--design", "braun", "--view", "MINI", "--new-instance"])
            with patch("rigbay.config.config_path", return_value=cfg_p):
                loaded = RigbayConfig.load()
                cli_base = rigbay_main._collect_cli_baseline(loaded, args)
                loaded._ephemeral = True
                rigbay_main._apply_cli_to_cfg(loaded, args)
                win = RigbayWindow(loaded)
                try:
                    loaded._cli_baseline = cli_base
                    win.apply_view("MINI", animate=False, persist=False)
                    win._save_debounce_timer.stop()
                    loaded._ephemeral = False
                    app.processEvents()
                    # Mid-session unrelated save must NOT leak CLI overrides onto disk
                    win.toggle_lock()
                    mid_disk = json.loads(cfg_p.read_text(encoding="utf-8"))
                    self.assertEqual(mid_disk["design"], "romulus")
                    self.assertEqual(mid_disk["active_view"], "ALL")
                    self.assertEqual(mid_disk["height"], 860)
                    with patch.object(app, "quit"):
                        win.quit_app()
                    end_disk = json.loads(cfg_p.read_text(encoding="utf-8"))
                    self.assertEqual(end_disk["design"], "romulus")
                    self.assertEqual(end_disk["active_view"], "ALL")
                    self.assertEqual(end_disk["height"], 860)
                finally:
                    win._quitting = True
                    win.close()
                    app.processEvents()

        # 3) _apply_design_and_theme & set_dock_mode(True) avoid telemetry push; Thermals/Network restyle in-place
        cfg3 = RigbayConfig(show_tray=False, kwin_blur=False, boot_animation=False, animations=False)
        win3 = RigbayWindow(cfg3)
        try:
            with patch.object(win3, "_apply_telemetry") as apply_mock:
                win3._apply_design_and_theme()
                win3.set_dock_mode(True, persist=False)
            apply_mock.assert_not_called()
        finally:
            win3._quitting = True
            win3.close()
            app.processEvents()

        pal_a = get_theme("romulus-crt", "", "romulus")
        pal_b = get_theme("swiss-paper", "", "eink")
        th_body = ThermalsModuleBody(pal_a)
        cpu_m = CpuMetrics("TestCPU", 10.0, [10.0], 3.5, 4.5, 50.0, None, 0.2, 0.2, 0.2, 1, 1)
        mem_m = MemoryMetrics(32.0, 8.0, 24.0, 16.0, 8.0, 0.5, 0.0, 0.0, 0.0)
        th_body.update_thermals(
            SystemSnapshot("host", "6.12", 100.0, cpu_m, mem_m, temps=[TempReading("k10temp", "CPU Tctl", 50.0, "cpu")])
        )
        lbl_k, lbl_v = th_body._cells[0][0], th_body._cells[0][1]
        th_body.apply_design_and_theme(get_design("eink"), pal_b)
        self.assertIn(pal_b.text_muted, lbl_k.styleSheet())
        self.assertIn(pal_b.accent, lbl_v.styleSheet())

        net_body = NetworkModuleBody(pal_a)
        net_body.update_network(NetworkSnapshot(services=[ListeningService(8000, "vLLM", "127.0.0.1", "LLM")]))
        svc_tag = net_body._svc_tags[0][0]
        net_body.apply_design_and_theme(get_design("eink"), pal_b)
        self.assertIn(net_body._svc_color("LLM", pal_b), svc_tag.styleSheet())

        # 4) GpuModuleBody / MemoryModuleBody propagate thresholds to child bars
        t_custom = RigbayConfig(warn_vram_pct=77.0).thresholds()
        gpu_b = GpuModuleBody(pal_a)
        gpu_b.set_thresholds(t_custom)
        self.assertEqual(gpu_b._b_vram._thresholds.vram_pct, 77.0)
        mem_b = MemoryModuleBody(pal_a)
        mem_b.set_thresholds(t_custom)
        self.assertEqual(mem_b._bar._thresholds.vram_pct, 77.0)

        # 5) ProcessDccCollector(auto_start=False) does not spawn threads & Unreal DDC covers both paths
        pc = ProcessDccCollector(scan_caches=True, auto_start=False)
        self.assertIsNone(pc._cache_thread)
        self.assertIsNone(pc._proc_thread)
        pc.stop()
        buckets, _nuke, _hou = _linux_reclaim_buckets(Path("/home/demo"), lambda _r, _p: [])
        ue = [b for b in buckets if b[0] == "Unreal Engine DDC"][0]
        self.assertIn(".config/Epic/UnrealEngine/Common/DerivedDataCache", ue[4])

    def test_r4_clickable_banner_bounds_check(self) -> None:
        """GpuModuleBody banner ignores drag-out releases and emits only on press+release inside bounds."""
        from PyQt6.QtCore import QEvent, QPointF, Qt
        from PyQt6.QtGui import QMouseEvent
        from PyQt6.QtWidgets import QApplication

        from rigbay.theme import get_theme
        from rigbay.ui.modules import GpuModuleBody

        _app = QApplication.instance() or QApplication(["rigbay-test"])
        self.assertIsNotNone(_app)
        body = GpuModuleBody(get_theme("romulus-crt", "", "romulus"))
        body._banner.resize(120, 24)
        hits: list[int] = []
        body.processes_requested.connect(lambda: hits.append(1))

        def _mk(etype: QEvent.Type, pt: QPointF) -> QMouseEvent:
            return QMouseEvent(etype, pt, pt, Qt.MouseButton.LeftButton, Qt.MouseButton.LeftButton, Qt.KeyboardModifier.NoModifier)

        # Release without press -> ignored
        body._banner.mouseReleaseEvent(_mk(QEvent.Type.MouseButtonRelease, QPointF(10, 10)))
        self.assertEqual(len(hits), 0)
        # Press inside, drag outside and release -> ignored
        body._banner.mousePressEvent(_mk(QEvent.Type.MouseButtonPress, QPointF(10, 10)))
        body._banner.mouseReleaseEvent(_mk(QEvent.Type.MouseButtonRelease, QPointF(200, 10)))
        self.assertEqual(len(hits), 0)
        # Press inside, release inside -> emits once
        body._banner.mousePressEvent(_mk(QEvent.Type.MouseButtonPress, QPointF(10, 10)))
        body._banner.mouseReleaseEvent(_mk(QEvent.Type.MouseButtonRelease, QPointF(20, 10)))
        self.assertEqual(len(hits), 1)

    def test_r4_macos_app_bundle_and_optional_autostart(self) -> None:
        """macOS --install-desktop creates ~/Applications/Rigbay.app and only writes LaunchAgent on --autostart."""
        import plistlib
        import tempfile
        from pathlib import Path
        from unittest.mock import patch

        from rigbay.desktop import _install_macos, _uninstall_macos

        with tempfile.TemporaryDirectory() as td:
            home = Path(td)
            with (
                patch.object(Path, "home", return_value=home),
                patch("rigbay.desktop._build_macos_icns", return_value=False),
                patch("rigbay.desktop._register_macos_app"),
            ):
                written = _install_macos(autostart=False)
                app_dir = home / "Applications" / "Rigbay.app"
                plist_agent = home / "Library" / "LaunchAgents" / "com.rigbay.hud.plist"
                self.assertEqual(written, [app_dir])
                self.assertTrue((app_dir / "Contents" / "MacOS" / "Rigbay").is_file())
                self.assertFalse(plist_agent.exists())
                info = plistlib.loads((app_dir / "Contents" / "Info.plist").read_bytes())
                self.assertEqual(info["CFBundleExecutable"], "Rigbay")
                self.assertEqual(info["CFBundleIdentifier"], "com.rigbay.hud")

                written_auto = _install_macos(autostart=True)
                self.assertEqual(written_auto, [app_dir, plist_agent])
                agent = plistlib.loads(plist_agent.read_bytes())
                self.assertTrue(agent["RunAtLoad"])
                self.assertEqual(agent["ProgramArguments"], [str(app_dir / "Contents" / "MacOS" / "Rigbay")])

                removed = _uninstall_macos()
                self.assertEqual(removed, [app_dir, plist_agent])
                self.assertFalse(app_dir.exists())
                self.assertFalse(plist_agent.exists())

    def test_r4_venv_launcher_resolution_all_platforms(self) -> None:
        """Linux, macOS, and Windows desktop launchers prefer active venv over stale PATH binaries."""
        import tempfile
        from pathlib import Path
        from unittest.mock import patch

        from rigbay.desktop import (
            _quote_desktop_arg,
            _resolve_exec_cmd,
            _resolve_posix_exec_argv,
            _resolve_windows_launch,
        )

        with tempfile.TemporaryDirectory() as td:
            vbin = Path(td) / "venv" / "bin"
            vbin.mkdir(parents=True)
            vpy = vbin / "python3"
            vpy.write_text("", encoding="utf-8")
            vrig = vbin / "rigbay"
            vrig.write_text("#!/bin/sh\n", encoding="utf-8")
            vrig.chmod(0o755)

            # 1) POSIX venv with sibling rigbay ignores /usr/bin/rigbay on PATH
            with (
                patch("rigbay.desktop.sys.executable", str(vpy)),
                patch("rigbay.desktop._in_virtualenv", return_value=True),
                patch("rigbay.desktop.shutil.which", return_value="/usr/bin/rigbay"),
            ):
                self.assertEqual(_resolve_posix_exec_argv(), [str(vrig)])
                self.assertEqual(_resolve_exec_cmd(), _quote_desktop_arg(str(vrig)))

            # 2) POSIX venv without sibling rigbay falls back to venv python -m rigbay (never PATH)
            vrig.unlink()
            with (
                patch("rigbay.desktop.sys.executable", str(vpy)),
                patch("rigbay.desktop._in_virtualenv", return_value=True),
                patch("rigbay.desktop.shutil.which", return_value="/usr/bin/rigbay"),
            ):
                self.assertEqual(_resolve_posix_exec_argv(), [str(vpy), "-m", "rigbay"])

            # 3) Windows venv prefers sibling rigbayw.exe over PATH, then pythonw.exe -m rigbay
            wscripts = Path(td) / "winvenv" / "Scripts"
            wscripts.mkdir(parents=True)
            wpy = wscripts / "python.exe"
            wpyw = wscripts / "pythonw.exe"
            wrigw = wscripts / "rigbayw.exe"
            wpy.write_text("", encoding="utf-8")
            wpyw.write_text("", encoding="utf-8")
            wrigw.write_text("", encoding="utf-8")

            with (
                patch("rigbay.desktop.sys.executable", str(wpy)),
                patch("rigbay.desktop._in_virtualenv", return_value=True),
                patch("rigbay.desktop.shutil.which", return_value=r"C:\Global\rigbayw.exe"),
            ):
                self.assertEqual(_resolve_windows_launch(), (str(wrigw), ""))
            wrigw.unlink()
            with (
                patch("rigbay.desktop.sys.executable", str(wpy)),
                patch("rigbay.desktop._in_virtualenv", return_value=True),
                patch("rigbay.desktop.shutil.which", return_value=r"C:\Global\rigbayw.exe"),
            ):
                self.assertEqual(_resolve_windows_launch(), (str(wpyw), "-m rigbay"))

    def test_r4_check_quality_script_passes(self) -> None:
        """scripts/check_quality.py --skip-tests passes with exit code 0."""
        import subprocess
        import sys
        from pathlib import Path

        repo_root = Path(__file__).resolve().parent.parent
        script = repo_root / "scripts" / "check_quality.py"
        self.assertTrue(script.is_file(), "scripts/check_quality.py must exist")
        proc = subprocess.run(
            [sys.executable, str(script), "--skip-tests"],
            cwd=str(repo_root),
            capture_output=True,
            text=True,
            timeout=60,
            check=False,
        )
        self.assertEqual(proc.returncode, 0, f"check_quality.py failed:\n{proc.stdout}\n{proc.stderr}")


if __name__ == "__main__":
    unittest.main()
