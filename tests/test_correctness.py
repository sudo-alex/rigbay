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

    def test_c8_negative_coords_caution_keys_regexes_sizes_kernels_and_bg_path(self) -> None:
        """Verify all 7 C8 correctness fixes: negative x/y, caution dismissal keys, anchored process tags, sizes, kernels, relative bg path."""
        import os
        from pathlib import Path
        import tempfile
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
        from pathlib import Path
        import tempfile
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
        from pathlib import Path
        import tempfile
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
        from pathlib import Path
        import tempfile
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
        from pathlib import Path
        import tempfile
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
                patch("PyQt6.QtWidgets.QApplication", return_value=app),
                patch.object(app, "exec", side_effect=_fake_exec),
                patch.object(app, "quit"),
                patch.object(RigbayWindow, "show", _capture_show),
            ):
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


if __name__ == "__main__":
    unittest.main()
