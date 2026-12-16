"""Automated tests for Rigbay: real Qt mouse-click collapse, ARGB+compositor transparency, hardware auto-gen."""

from __future__ import annotations

import os
from pathlib import Path
import tempfile
import threading
import time
import unittest

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

from rigbay.collectors import (  # noqa: E402
    DccAppStatus,
    DccCacheStatus,
    DiskUsageScanner,
    GpuCollector,
    LlmCollector,
    LlmMetrics,
    NetworkCollector,
    PackageCollector,
    ProcessDccCollector,
    ProcessDccSnapshot,
    SessionPeakTracker,
    StorageCollector,
    SystemCollector,
    TopProcessEntry,
    classify_dcc_app,
    detect_old_kernels_from_dpkg_status,
    parse_proc_net_dev,
    parse_proc_net_tcp,
    parse_proc_stat_cores,
    parse_prometheus_metrics,
    shorten_model_name,
)
from rigbay.collectors.gpu import shorten_gpu_name  # noqa: E402
from rigbay.config import BUILTIN_PROFILES, RigbayConfig  # noqa: E402
from rigbay.hardware import probe_hardware  # noqa: E402
from rigbay.theme import (  # noqa: E402
    DESIGN_ORDER,
    PALETTE_ORDER,
    _parse_kde_rgb,
    build_stylesheet,
    get_design,
    get_theme,
    is_light_palette,
    thermal_color,
)


class TestConfigThemeHardware(unittest.TestCase):
    def test_config_roundtrip_and_clamp(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            p = Path(td) / "cfg.json"
            cfg = RigbayConfig(
                width=99999,
                opacity=0.05,
                opacity_mode="invalid",
                window_mode="invalid",
                design="fallout",
                palette="muthur-amber",
                custom_views={"BENCH": {"cpu": True, "memory": True}},
            )
            cfg.save(p)
            loaded = RigbayConfig.load(p)
            self.assertEqual(loaded.width, 1400)
            self.assertEqual(loaded.opacity, 0.25)
            self.assertEqual(loaded.opacity_mode, "auto")
            self.assertEqual(loaded.window_mode, "top")
            self.assertEqual(loaded.design, "fallout")
            self.assertEqual(loaded.palette, "muthur-amber")
            self.assertIn("BENCH", loaded.custom_views)

    def test_all_designs_and_palettes(self) -> None:
        self.assertEqual(len(DESIGN_ORDER), 8)
        self.assertEqual(len(PALETTE_ORDER), 12)
        for must_have in ("nerv", "lcars", "dotmatrix", "eink"):
            self.assertIn(must_have, DESIGN_ORDER)
        for prof in ("NERV TACTICAL", "DCC WORKSTATION", "LCARS BRIDGE", "SWISS DAYLIGHT", "MINIMAL BAR"):
            self.assertIn(prof, BUILTIN_PROFILES)
        self.assertTrue(is_light_palette(get_theme("swiss-paper")))
        self.assertFalse(is_light_palette(get_theme("lcars-tng")))
        for did in DESIGN_ORDER:
            des = get_design(did)
            pal = get_theme("auto", design_id=did)
            qss = build_stylesheet(pal, des)
            self.assertIn("background: transparent", qss)
        for pid in PALETTE_ORDER:
            pal = get_theme(pid)
            self.assertTrue(pal.bg_shell.startswith("#"))
            self.assertTrue(pal.accent.startswith("#"))
            self.assertEqual(thermal_color(95.0, pal), pal.hot)
            self.assertEqual(thermal_color(40.0, pal), pal.accent)

    def test_kde_rgb_parser(self) -> None:
        self.assertEqual(_parse_kde_rgb("61,174,233"), (61, 174, 233))
        self.assertIsNone(_parse_kde_rgb("invalid"))
        self.assertIsNone(_parse_kde_rgb("300,0,0"))

    def test_gpu_name_shortening(self) -> None:
        self.assertEqual(shorten_gpu_name("NVIDIA GeForce RTX 4090"), "RTX 4090")
        self.assertEqual(
            shorten_gpu_name("NVIDIA RTX PRO 6000 Blackwell Max-Q Workstation Edition"),
            "RTX PRO 6000 Blackwell Max-Q",
        )

    def test_hardware_auto_discovery(self) -> None:
        prof = probe_hardware()
        self.assertGreater(prof.cpu_cores, 0)
        self.assertGreater(prof.ram_gib, 0.5)
        self.assertGreater(len(prof.modules), 0)
        self.assertIn("ALL", prof.preset_views)
        self.assertIn("MINI", prof.preset_views)
        gpu_mods = [m for m in prof.modules if m.kind == "gpu"]
        self.assertEqual(len(gpu_mods), prof.gpu_count)


class TestCollectors(unittest.TestCase):
    def test_live_collectors(self) -> None:
        gc = GpuCollector()
        sc = SystemCollector()
        stc = StorageCollector()
        try:
            time.sleep(0.15)
            gpus = gc.sample()
            sys_snap = sc.sample(gpus)
            sto_snap = stc.sample(sys_snap.nvme_temps)

            self.assertGreater(sys_snap.memory.total_gib, 0.5)
            self.assertGreaterEqual(sys_snap.memory.available_gib, 0.0)
            self.assertGreater(len(sys_snap.cpu.per_core_pct), 0)
            for t in sys_snap.temps:
                self.assertGreater(t.temp_c, 1.0)
                self.assertLess(t.temp_c, 120.0)
            for m in sto_snap.mounts:
                self.assertNotEqual(m.mountpoint, "/boot/efi")
            self.assertGreaterEqual(sto_snap.total_read_iops, 0.0)
            self.assertGreaterEqual(sto_snap.total_write_iops, 0.0)
        finally:
            gc.close()

    def test_directory_scanner_on_tempdir(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            sub = Path(td) / "big_dir"
            sub.mkdir()
            (sub / "blob.bin").write_bytes(b"\x00" * 65536)
            (Path(td) / "small.txt").write_bytes(b"hello")
            ev = threading.Event()
            res = DiskUsageScanner.scan_directory(td, ev)
            self.assertTrue(any(e.name == "big_dir" and e.is_dir for e in res))
            self.assertEqual(res[0].name, "big_dir")

    def test_package_collector(self) -> None:
        inv = PackageCollector.collect_all()
        self.assertGreater(len(inv.entries), 0)
        self.assertIn("apt-manual", inv.counts)

    def test_llm_prometheus_parser_and_tok_s_delta(self) -> None:
        sample1 = """
        # HELP vllm:generation_tokens_total Number of generation tokens processed.
        vllm:generation_tokens_total{model_name="Qwen/Qwen3-32B-Instruct"} 1000.0
        vllm:prompt_tokens_total{model_name="Qwen/Qwen3-32B-Instruct"} 5000.0
        vllm:gpu_cache_usage_perc{model_name="Qwen/Qwen3-32B-Instruct"} 0.42
        vllm:num_requests_running{model_name="Qwen/Qwen3-32B-Instruct"} 2.0
        vllm:num_requests_waiting{model_name="Qwen/Qwen3-32B-Instruct"} 1.0
        """
        parsed, model = parse_prometheus_metrics(sample1)
        self.assertEqual(parsed["vllm:generation_tokens_total"], 1000.0)
        self.assertEqual(model, "Qwen/Qwen3-32B-Instruct")
        self.assertEqual(shorten_model_name(model), "Qwen3-32B")

        col = LlmCollector(auto_start=False)
        m1 = col._compute_metrics_from_prom(sample1, "127.0.0.1:8001", "http://127.0.0.1:8001")
        self.assertIsNotNone(m1)
        assert m1 is not None
        self.assertTrue(m1.active)
        self.assertEqual(m1.engine, "vLLM")
        self.assertEqual(m1.model, "Qwen3-32B")
        self.assertAlmostEqual(m1.kv_cache_pct or 0.0, 42.0, places=1)
        self.assertEqual(m1.requests_running, 2)
        self.assertEqual(m1.requests_waiting, 1)

        time.sleep(0.15)
        sample2 = sample1.replace("1000.0", "1060.0")
        m2 = col._compute_metrics_from_prom(sample2, "127.0.0.1:8001", "http://127.0.0.1:8001")
        assert m2 is not None
        self.assertGreater(m2.tok_per_s, 10.0)
        self.assertEqual(m2.status, "INFERENCING")

    def test_network_proc_parsers_and_live_collector(self) -> None:
        fake_dev = (
            "Inter-|   Receive | Transmit\n"
            " face |bytes packets errs drop fifo frame compressed multicast|bytes packets\n"
            "    lo: 12345 10 0 0 0 0 0 0 12345 10 0 0 0 0 0 0\n"
            "docker0: 999 1 0 0 0 0 0 0 999 1 0 0 0 0 0 0\n"
            "enp12s0: 1000000 100 0 0 0 0 0 0 500000 50 0 0 0 0 0 0\n"
        )
        parsed = parse_proc_net_dev(fake_dev)
        self.assertNotIn("lo", parsed)
        self.assertNotIn("docker0", parsed)
        self.assertEqual(parsed["enp12s0"], (1000000, 500000))

        fake_tcp = (
            "  sl  local_address rem_address   st tx_queue rx_queue\n"
            "   0: 0100007F:1F90 00000000:0000 0A 00000000:00000000\n"  # 127.0.0.1:8080 LISTEN
            "   1: 00000000:1F40 00000000:0000 0A 00000000:00000000\n"  # 0.0.0.0:8000 LISTEN
            "   2: 0100007F:9999 0100007F:1F90 01 00000000:00000000\n"  # ESTABLISHED (ignored)
        )
        socks = parse_proc_net_tcp(fake_tcp, ipv6=False)
        self.assertIn((8080, "127.0.0.1"), socks)
        self.assertIn((8000, "0.0.0.0"), socks)
        self.assertEqual(len(socks), 2)

        nc = NetworkCollector()
        snap = nc.sample()
        self.assertGreaterEqual(snap.total_rx_mbps, 0.0)
        self.assertGreaterEqual(snap.total_tx_mbps, 0.0)

    def test_old_kernels_and_reclaim_scanner(self) -> None:
        fake_status = (
            "Package: linux-image-7.3.8-amd64\n"
            "Status: install ok installed\n"
            "Installed-Size: 100000\n\n"
            "Package: linux-image-7.3.6-amd64\n"
            "Status: install ok installed\n"
            "Installed-Size: 95000\n\n"
            "Package: linux-modules-7.3.6-amd64\n"
            "Status: install ok installed\n"
            "Installed-Size: 25000\n\n"
            "Package: linux-image-7.3.5-amd64\n"
            "Status: deinstall ok config-files\n"
            "Installed-Size: 90000\n"
        )
        old_vers, size_bytes = detect_old_kernels_from_dpkg_status(fake_status, "7.3.8-amd64")
        self.assertEqual(old_vers, ["7.3.6-amd64"])
        self.assertEqual(size_bytes, (95000 + 25000) * 1024)

        ev = threading.Event()
        items = DiskUsageScanner.scan_reclaimable(ev)
        self.assertIsInstance(items, list)

    def test_proc_stat_per_core_split_and_high_core_scaling(self) -> None:
        # Simulate a 128-thread Threadripper / EPYC /proc/stat snapshot
        lines = ["cpu  1000 0 200 8800 50 0 0 0 0 0"]
        for c in range(128):
            lines.append(f"cpu{c} {100 + c} 10 {20 + (c % 5)} 800 15 2 1 0 0 0")
        parsed = parse_proc_stat_cores("\n".join(lines))
        self.assertEqual(len(parsed), 128)
        self.assertEqual(parsed[0][0], 110)  # user + nice
        self.assertEqual(parsed[0][1], 23)   # sys + irq + softirq

        from rigbay.ui.widgets import HtopCoreMatrix
        for n in (4, 8, 16, 32, 64, 128, 256):
            for mode in ("htop", "heat"):
                cols, rows, h = HtopCoreMatrix.layout_spec(n, mode)
                self.assertGreaterEqual(cols * rows, n)
                self.assertLessEqual(h, 244, f"{n}T {mode} height must stay compact")

    def test_dcc_classifier_processes_and_session_peaks(self) -> None:
        self.assertEqual(classify_dcc_app("Nuke15.1", "/opt/Nuke15.1v3/Nuke15.1 --nukex"), ("Nuke", "COMP"))
        self.assertEqual(classify_dcc_app("houdinifx", "/opt/hfs20.5/bin/houdinifx"), ("Houdini FX", "SIM/COOK"))
        self.assertEqual(classify_dcc_app("karma", "/opt/hfs20.5/bin/karma --xpu"), ("Karma XPU", "RENDER"))
        self.assertEqual(classify_dcc_app("ShaderCompileWo", "ShaderCompileWorker"), ("Unreal Shaders", "SHADER"))
        self.assertEqual(classify_dcc_app("resolve", "/opt/resolve/bin/resolve"), ("DaVinci Resolve", "COLOR"))
        self.assertEqual(classify_dcc_app("bash", "/bin/bash"), ("", ""))

        pc = ProcessDccCollector(poll_interval_s=1.0, scan_caches=False)
        snap = pc.sample(gpus=[], llm=None, force=True)
        self.assertIsInstance(snap.top_ram, list)
        self.assertIn(snap.workload_mode, ("DCC", "GAME", "LLM", "IDLE"))

        gc = GpuCollector()
        sc = SystemCollector()
        stc = StorageCollector()
        try:
            gpus = gc.sample()
            sys_snap = sc.sample(gpus)
            sto_snap = stc.sample(sys_snap.nvme_temps)
            tracker = SessionPeakTracker()
            tracker.update(gpus, sys_snap, sto_snap, LlmMetrics(active=True, tok_per_s=64.5))
            self.assertGreaterEqual(tracker.peaks.max_tok_per_s, 64.5)
            md = tracker.to_markdown_report("void", "2xGPU · 8C")
            self.assertIn("Rigbay Session Peak Report", md)
            self.assertIn("64.5 tok/s", md)
            tracker.reset()
            self.assertEqual(tracker.peaks.samples, 0)
        finally:
            gc.close()


class TestHeadlessModularUI(unittest.TestCase):
    def test_real_mouse_click_collapse_opacity_and_custom_views(self) -> None:
        from PyQt6.QtCore import QPoint, Qt
        from PyQt6.QtTest import QTest
        from PyQt6.QtWidgets import QApplication
        from rigbay.ui.main_window import RigbayWindow

        app = QApplication.instance() or QApplication([])
        app.setStyle("Fusion")
        cfg = RigbayConfig(
            show_tray=False,
            kwin_blur=False,
            design="romulus",
            palette="auto",
            opacity=0.68,
            opacity_mode="both",
            _ephemeral=True,
        )
        win = RigbayWindow(cfg)
        try:
            win.show()
            for _ in range(3):
                win.tick()
                win.step_animations_once(0.05)
                app.processEvents()

            # 0) Verify cycling through all 6 distinct UI Designs works cleanly
            for did in DESIGN_ORDER:
                win.set_design(did)
                win.step_animations_once(0.04)
                app.processEvents()
                self.assertEqual(win._design.id, did)
            win.set_design("romulus")

            # 0B) Verify PhosphorScope hover crosshair + HtopCoreMatrix 8T..256T modes & hover
            assert win._cpu_body is not None
            scope = win._cpu_body._scope
            scope.set_hover_index(len(scope._series1) - 11)
            app.processEvents()
            txt = scope.hover_readout_text()
            self.assertTrue(txt.startswith("-10s "), f"Unexpected hover readout: {txt}")
            scope.set_hover_index(None)

            for cview in ("htop", "heat", "eq", "htop"):
                win.set_cpu_view(cview)
                app.processEvents()
                self.assertEqual(win._cpu_body.view_mode, cview)
            # Test high-core 128T payload & hover readout directly in HtopCoreMatrix
            win._cpu_body._matrix.set_cores([(78.0, 12.0, 4.0)] * 128, animate=False)
            win._cpu_body._matrix.set_hover_core(95)
            htxt = win._cpu_body._matrix.hover_readout_text()
            self.assertIn("C095", htxt)
            self.assertIn("U78", htxt)
            win._cpu_body._matrix.set_hover_core(None)

            # 0C) Verify Live LLM metrics sub-strip renders inside GPU bay when active
            if win._gpu_bodies:
                win.set_llm_override(
                    LlmMetrics(
                        active=True,
                        engine="vLLM",
                        model="Qwen3-32B",
                        endpoint="127.0.0.1:8001",
                        tok_per_s=52.4,
                        kv_cache_pct=38.0,
                        requests_running=1,
                        status="INFERENCING",
                    )
                )
                win.tick()
                app.processEvents()
                self.assertTrue(
                    any(gb._llm_wrap.isVisible() for gb in win._gpu_bodies.values()),
                    "Active LLM telemetry strip should be visible on the inference GPU bay",
                )
                win.set_llm_override(None)

            # 0D) Verify Thermal/Memory CautionBanner triggers, jumps & clears
            win.set_caution_override(["GPU1 84°C", "RAM 3.2G AVAIL"], "memory")
            win.tick()
            app.processEvents()
            self.assertTrue(win._caution.isVisible())
            win.set_caution_override(None)
            win.tick()
            app.processEvents()
            self.assertFalse(win._caution.isVisible())

            # 0E) Verify Slim Horizontal Edge Dock Bar + pill click restore
            win.set_dock_mode(True)
            app.processEvents()
            self.assertTrue(win.dock_bar.isVisible())
            self.assertFalse(win.isVisible())
            win.dock_bar.module_clicked.emit("cpu")
            app.processEvents()
            self.assertFalse(win.dock_bar.isVisible())
            self.assertTrue(win.isVisible())
            self.assertTrue(win._sections["cpu"].is_expanded)

            # 0F) Verify Composite Profiles (built-in + save/delete custom)
            self.assertTrue(win.apply_profile("LCARS BRIDGE", animate=False))
            self.assertEqual(win._design.id, "lcars")
            self.assertTrue(win.apply_profile("SWISS DAYLIGHT", animate=False))
            self.assertEqual(win._design.id, "eink")
            self.assertTrue(win.apply_profile("DCC WORKSTATION", animate=False))
            self.assertEqual(win._cfg.active_view, "DCC")
            self.assertTrue(win.apply_profile("NERV TACTICAL", animate=False))
            self.assertEqual(win._design.id, "nerv")
            self.assertEqual(win._palette.id, "nerv-magi")
            win.save_custom_profile("NIGHT OPS")
            self.assertIn("NIGHT OPS", win._cfg.profiles)
            win.delete_custom_profile("NIGHT OPS")
            self.assertNotIn("NIGHT OPS", win._cfg.profiles)

            # 0G) Verify Top Processes & DCC module, Command Palette (/), Help (?), Peaks (P), & Auto-Profile
            mock_dcc = ProcessDccSnapshot(
                top_ram=[
                    TopProcessEntry(101, "Houdini FX", "/opt/hfs20.5/bin/houdinifx", 64.0, 24.5, 4200.0, "DCC"),
                    TopProcessEntry(102, "Nuke", "/opt/Nuke15.1/Nuke15.1 --nukex", 18.2, 11.4, 2100.0, "DCC"),
                    TopProcessEntry(103, "vLLM Engine", "vllm serve", 4.0, 4.1, 67100.0, "LLM"),
                ],
                top_cpu=[TopProcessEntry(101, "Houdini FX", "/opt/hfs20.5/bin/houdinifx", 64.0, 24.5, 4200.0, "DCC")],
                top_vram=[TopProcessEntry(103, "vLLM Engine", "vllm serve", 4.0, 4.1, 67100.0, "LLM")],
                active_dccs=[
                    DccAppStatus("Houdini FX", "SIM/COOK", 101, 64.0, 24.5, 4200.0, 1),
                    DccAppStatus("Nuke", "COMP", 102, 18.2, 11.4, 2100.0, 1),
                ],
                shader_workers=12,
                dcc_caches=[DccCacheStatus("NUKE", "Nuke Disk Cache", "/var/tmp/nuke-u1000", 14 * 1024**3, "rm -rf /var/tmp/nuke-u1000/*")],
                workload_mode="DCC",
            )
            win.set_proc_override(mock_dcc)
            win._sections["processes"].set_expanded(True, animate=False)
            win.tick()
            app.processEvents()
            assert win._processes_body is not None
            self.assertTrue(win._processes_body._dcc_bar.isVisible())
            self.assertTrue(win._processes_body._shader_tag.isVisible())
            self.assertTrue(win._processes_body._cache_btn.isVisible())
            self.assertIn("HOUDINI FX", win._sections["processes"]._header._summary.text())

            # Command Palette executes commands cleanly
            win.open_command_palette()
            self.assertTrue(win._cmd_palette.isVisible())
            win._execute_palette_command("design:lcars")
            self.assertEqual(win._design.id, "lcars")
            win._execute_palette_command("opacity:65")
            self.assertAlmostEqual(win._cfg.opacity, 0.65, places=2)
            win._execute_palette_command("act:peaks")
            self.assertTrue(win._peak_strip.isVisible())
            md_rep = win.copy_peak_report()
            self.assertIn("Rigbay Session Peak Report", md_rep)
            win._execute_palette_command("act:peaks")
            self.assertFalse(win._peak_strip.isVisible())

            # Help overlay toggles cleanly
            win.toggle_help_overlay()
            self.assertTrue(win._help_overlay.isVisible())
            win.toggle_help_overlay()
            self.assertFalse(win._help_overlay.isVisible())

            # Auto-profile switches on 2 sustained DCC ticks and restores after 6 IDLE ticks
            win.set_design("romulus")
            win.set_palette("auto")
            win._cfg.auto_profile = True
            win._handle_auto_profile("DCC")
            win._handle_auto_profile("DCC")
            self.assertEqual(win._cfg.active_view, "DCC")
            for _ in range(6):
                win._handle_auto_profile("IDLE")
            self.assertEqual(win._design.id, "romulus")
            win._cfg.auto_profile = False
            win.set_proc_override(None)

            # 1) Verify REAL Qt mouse click on the `[-]` collapse button & header collapses and expands!
            cpu_sec = win._sections["cpu"]
            self.assertTrue(cpu_sec.is_expanded)
            # Click directly on the left chevron region (x=10, y=12) where the user clicked!
            QTest.mouseClick(cpu_sec._header, Qt.MouseButton.LeftButton, pos=QPoint(10, 12))
            app.processEvents()
            self.assertFalse(cpu_sec.is_expanded, "Real mouse click on [-] must collapse section")
            # Click again to expand
            QTest.mouseClick(cpu_sec._header, Qt.MouseButton.LeftButton, pos=QPoint(10, 12))
            app.processEvents()
            self.assertTrue(cpu_sec.is_expanded, "Second mouse click on [+] must expand section")

            # 2) Verify REAL mouse click on OpacityBar changes BOTH config.opacity AND windowOpacity!
            prev_op = win._cfg.opacity
            QTest.mouseClick(win._opacity_bar, Qt.MouseButton.LeftButton, pos=QPoint(14, 10))
            app.processEvents()
            self.assertLess(win._cfg.opacity, prev_op)
            self.assertLess(win.windowOpacity(), 0.75)

            # 3) Verify genuine per-pixel ARGB translucent alpha in glass mode
            from rigbay.tools.verify import _measure_internal_bg_alpha
            win.set_opacity_mode("glass")
            win.set_opacity(0.60)
            app.processEvents()
            img = win.grab().toImage().convertToFormat(win.grab().toImage().Format.Format_ARGB32)
            self.assertLess(_measure_internal_bg_alpha(img), 185, "Background glass must have genuine translucent alpha")

            # 4) Verify auto-fit shrinks window on MINI view + custom view save/delete
            win.apply_view("ALL", animate=False)
            full_h = win.height()
            win.apply_view("MINI", animate=False)
            self.assertTrue(all(not s.is_expanded for s in win._sections.values()))
            self.assertLess(win.height(), full_h, "Auto-fit should shrink window when all sections collapse")

            win._sections["cpu"].set_expanded(True, animate=False)
            win.save_custom_view("MYRIG")
            self.assertIn("MYRIG", win._cfg.custom_views)
            win.delete_custom_view("MYRIG")
            self.assertNotIn("MYRIG", win._cfg.custom_views)

            # 5) Verify single-letter shortcuts do NOT steal typing when QLineEdit has focus
            from PyQt6.QtGui import QShortcut
            win.set_design("romulus")
            win.activateWindow()
            win.open_command_palette()
            win._cmd_palette._input.setFocus()
            app.processEvents()
            self.assertTrue(win._cmd_palette.isVisible())
            d_shortcuts = [sc for sc in win.findChildren(QShortcut) if sc.key().toString() == "D"]
            self.assertTrue(len(d_shortcuts) >= 1)
            if win._cmd_palette._input.hasFocus():
                d_shortcuts[0].activated.emit()
                app.processEvents()
                self.assertEqual(win._design.id, "romulus", "Shortcut must not fire while QLineEdit has focus")
            win._cmd_palette.close_palette()
            app.processEvents()

            # 6) Verify off-screen saved coordinates recover safely onto a connected screen
            win._cfg.x = 99999
            win._cfg.y = 99999
            win._restore_geometry()
            self.assertLess(win.x(), 99999)
            self.assertLess(win.y(), 99999)
        finally:
            win.close()
            app.processEvents()

    def test_wayland_x11_isolation_and_diagnostics(self) -> None:
        from unittest.mock import patch
        from rigbay import x11_effects

        # Simulate native Wayland with XWayland ALSO exporting DISPLAY=:0
        with patch.dict(os.environ, {"DISPLAY": ":0", "WAYLAND_DISPLAY": "wayland-0"}, clear=False):
            with patch.object(x11_effects, "active_qt_platform", return_value="wayland"):
                self.assertTrue(x11_effects.is_wayland_platform())
                self.assertFalse(x11_effects._x11_active(), "Must never invoke libX11 on Wayland/XWayland")
                self.assertIsNone(x11_effects._load_x11())
                diag = x11_effects.inspect_x11_window(0xDEADBEEF)
                self.assertFalse(diag.is_x11)
                self.assertTrue(diag.compositor_active)
                self.assertEqual(diag.window_depth, 32)
                self.assertIn("Wayland", diag.note)
                ok, msg = x11_effects.resume_kwin_compositor()
                self.assertTrue(ok)
                self.assertIn("Wayland", msg)

    def test_ubuntu_lts_kernels_fonts_system_and_config_hardening(self) -> None:
        from rigbay.theme import pick_mono_font_family
        import subprocess
        import tempfile

        # Ubuntu 24.04 / 26.04 LTS kernel package naming (-generic / -hwe)
        ubuntu_dpkg = (
            "Package: linux-image-6.8.0-45-generic\n"
            "Status: install ok installed\n"
            "Installed-Size: 15000\n\n"
            "Package: linux-modules-extra-6.8.0-45-generic\n"
            "Status: install ok installed\n"
            "Installed-Size: 280000\n\n"
            "Package: linux-headers-6.8.0-45-generic\n"
            "Status: install ok installed\n"
            "Installed-Size: 80000\n\n"
            "Package: linux-image-6.14.0-12-generic\n"
            "Status: install ok installed\n"
            "Installed-Size: 16000\n\n"
        )
        old_vers, old_bytes = detect_old_kernels_from_dpkg_status(ubuntu_dpkg, running_release="6.14.0-12-generic")
        self.assertEqual(old_vers, ["6.8.0-45-generic"])
        self.assertEqual(old_bytes, (15000 + 280000 + 80000) * 1024)

        # Dynamic monospace font picker works on fresh Ubuntu without Hack installed
        fam = pick_mono_font_family()
        self.assertIsInstance(fam, str)
        self.assertTrue(len(fam) > 0)

        # SystemCollector with scan_processes=False avoids duplicate process scans
        sc = SystemCollector(scan_processes=False)
        snap = sc.sample([])
        self.assertEqual(snap.top_processes, [])

        # Config recovers cleanly from malformed JSON/types & _ephemeral skips default writes
        with tempfile.TemporaryDirectory() as td:
            bad = Path(td) / "bad.json"
            bad.write_text('{"width": "not-an-int", "opacity": null}', encoding="utf-8")
            recovered = RigbayConfig.load(bad)
            self.assertEqual(recovered.width, 472)

            clean_out = Path(td) / "saved.json"
            cfg = RigbayConfig(width=512, _ephemeral=True)
            cfg.save(clean_out)
            self.assertNotIn("_ephemeral", clean_out.read_text(encoding="utf-8"))

        # install.sh --plan executes cleanly across distros
        inst = Path(__file__).resolve().parent.parent / "install.sh"
        proc = subprocess.run([str(inst), "--plan"], capture_output=True, text=True, timeout=10, check=False)
        self.assertEqual(proc.returncode, 0, proc.stderr)
        self.assertIn("rigbay.svg", proc.stdout)

        # pipx/uv desktop integration helper installs & uninstalls cleanly
        from unittest.mock import patch
        from rigbay.desktop import bundled_icon_path, install_desktop_integration, uninstall_desktop_integration

        self.assertTrue(bundled_icon_path().exists())
        with tempfile.TemporaryDirectory() as td:
            env = {"XDG_DATA_HOME": str(Path(td) / "share"), "XDG_CONFIG_HOME": str(Path(td) / "config")}
            with patch.dict(os.environ, env, clear=False):
                written = install_desktop_integration(autostart=True)
                self.assertEqual(len(written), 3)
                self.assertTrue((Path(td) / "share" / "applications" / "rigbay.desktop").exists())
                self.assertTrue((Path(td) / "share" / "icons" / "hicolor" / "scalable" / "apps" / "rigbay.svg").exists())
                self.assertTrue((Path(td) / "config" / "autostart" / "rigbay.desktop").exists())
                removed = uninstall_desktop_integration()
                self.assertEqual(len(removed), 3)

    def test_tray_cli_flags_tooltip_and_middle_click_dock(self) -> None:
        from PyQt6.QtWidgets import QApplication, QSystemTrayIcon
        from rigbay.__main__ import parse_args
        from rigbay.collectors.gpu import GpuMetrics
        from rigbay.ui.main_window import RigbayWindow

        self.assertTrue(parse_args(["--tray"]).tray)
        self.assertTrue(parse_args(["--no-tray"]).no_tray)

        app = QApplication.instance() or QApplication([])
        cfg = RigbayConfig(show_tray=False, kwin_blur=False, _ephemeral=True)
        win = RigbayWindow(cfg)
        try:
            # Toggle tray on & off cleanly without crashing in headless mode
            win.toggle_tray()
            self.assertTrue(win._cfg.show_tray)
            win.toggle_tray()
            self.assertFalse(win._cfg.show_tray)

            # Live tray tooltip includes GPU/CPU/RAM/LLM & caution indicator
            sc = SystemCollector(scan_processes=False)
            sys_snap = sc.sample([])
            demo_gpu = GpuMetrics(index=0, name="RTX 4090", short_name="RTX 4090", util_gpu_pct=42.0, temp_c=61.0)
            demo_llm = LlmMetrics(active=True, tok_per_s=72.5)
            tip = RigbayWindow._format_tray_tooltip([demo_gpu], sys_snap, demo_llm, ["GPU0 88°C"])
            self.assertIn("⚠ Rigbay", tip)
            self.assertIn("G0 61°C 42%", tip)
            self.assertIn("72.5 tok/s", tip)

            # Middle-click on tray toggles slim Edge Dock Bar
            self.assertFalse(win._cfg.dock_mode)
            win._on_tray_activated(QSystemTrayIcon.ActivationReason.MiddleClick)
            app.processEvents()
            self.assertTrue(win._cfg.dock_mode)
            win._on_tray_activated(QSystemTrayIcon.ActivationReason.MiddleClick)
            app.processEvents()
            self.assertFalse(win._cfg.dock_mode)
        finally:
            win.close()
            app.processEvents()

    def test_v090_backgrounds_advisor_security_and_0gpu_hero(self) -> None:
        import stat
        import tempfile
        from unittest.mock import patch
        from PyQt6.QtGui import QColor, QImage
        from PyQt6.QtWidgets import QApplication
        from rigbay.__main__ import parse_args
        from rigbay.collectors.dcc import safe_rm_command
        from rigbay.collectors.llm import LlmCollector
        from rigbay.ui.main_window import RigbayWindow
        from rigbay.x11_effects import X11DiagInfo

        # 1) CLI flags
        ns = parse_args(["--bg-image", "/tmp/demo.png", "--bg-preset", "blueprint", "--new-instance"])
        self.assertEqual(ns.bg_image, "/tmp/demo.png")
        self.assertEqual(ns.bg_preset, "blueprint")
        self.assertTrue(ns.new_instance)

        # 2) Safe shell-quoted cleanup command blocks dangerous paths & quotes spaces
        self.assertIsNone(safe_rm_command("/"))
        self.assertIsNone(safe_rm_command("/tmp"))
        self.assertIsNone(safe_rm_command(str(Path.home())))
        qcmd = safe_rm_command("/tmp/My Nuke Cache/dir", contents_only=True)
        self.assertIsNotNone(qcmd)
        self.assertIn("'/tmp/My Nuke Cache/dir'/*", qcmd or "")

        # 3) Config 0600 permissions when llm_api_key is set + RIGBAY_LLM_API_KEY env fallback
        with tempfile.TemporaryDirectory() as td:
            sec_path = Path(td) / "sec.json"
            c = RigbayConfig(llm_api_key="sk-test-secret", _ephemeral=True)
            c.save(sec_path)
            mode = stat.S_IMODE(sec_path.stat().st_mode)
            self.assertEqual(mode, 0o600)

            with patch.dict(os.environ, {"RIGBAY_LLM_API_KEY": "env-secret-123"}, clear=False):
                lc = LlmCollector(api_key="", auto_start=False)
                self.assertEqual(lc._api_key, "env-secret-123")

            # 4) Custom background image + blur + procedural presets + cached shell QPixmap + 0-GPU hero
            img_path = Path(td) / "backdrop.png"
            demo_img = QImage(160, 120, QImage.Format.Format_ARGB32)
            demo_img.fill(QColor(24, 90, 140))
            demo_img.save(str(img_path))

            app = QApplication.instance() or QApplication([])
            cfg = RigbayConfig(
                show_tray=False, kwin_blur=False, boot_animation=False,
                opacity=0.72, opacity_mode="auto", _ephemeral=True,
            )
            win = RigbayWindow(cfg)
            try:
                win.show()
                win.set_background_image(str(img_path))
                for mode_bg in ("fill", "fit", "stretch", "tile"):
                    win.set_background_mode(mode_bg)
                    app.processEvents()
                    _ = win.grab()
                win.toggle_background_blur()
                win.set_background_darkness(0.82)
                win.set_background_image("")
                for preset in ("blueprint", "hexmesh", "starfield", "topo", "none"):
                    win.set_background_preset(preset)
                    app.processEvents()
                    _ = win.grab()
                self.assertIsNotNone(win._shell_cache_pm)

                # Smart Transparency Advisor detects X11 compositor OFF cleanly
                win._x11_diag = X11DiagInfo(True, ":0", False, 0, 32, None, 0, "off")
                win._cfg.opacity_mode = "both"
                rec, banner, tag = win._transparency_advice()
                self.assertEqual(rec, "auto")
                self.assertIn("Compositor OFF", banner)
                self.assertIn("NO COMPOSITOR", tag)

                # 0-GPU laptop fallback updates hero dial labels to RAM USED / RAM FREE
                win._hero.update_summary(0.0, 0.0, 0.0, 0.0, 22.0, 48.0, animate=False, ram_used_gib=12.4, ram_tot_gib=32.0)
                self.assertEqual(win._hero._d_pwr._label, "RAM USED")
                self.assertEqual(win._hero._d_vram._label, "RAM FREE")
            finally:
                win.close()
                app.processEvents()

    def test_verify_bleed_detector_distinguishes_opaque_vs_transparent(self) -> None:
        from PyQt6.QtGui import QColor, QImage, QPainter
        from rigbay.tools.verify import _measure_checkerboard_bleed, _paint_checkerboard

        # Pure opaque dark window must measure 0.0% bleed
        opaque = QImage(300, 300, QImage.Format.Format_ARGB32)
        opaque.fill(QColor(8, 12, 10))
        self.assertEqual(_measure_checkerboard_bleed(opaque), 0.0)

        # Bare calibration checkerboard must measure ~100% bleed
        bare = QImage(300, 300, QImage.Format.Format_ARGB32)
        p = QPainter(bare)
        _paint_checkerboard(p, 300, 300)
        p.end()
        self.assertGreater(_measure_checkerboard_bleed(bare), 95.0)

        # 50% translucent glass over checkerboard must measure ~40-60% bleed
        semi = bare.copy()
        p2 = QPainter(semi)
        p2.fillRect(0, 0, 300, 300, QColor(8, 12, 10, 128))
        p2.end()
        bleed = _measure_checkerboard_bleed(semi)
        self.assertGreater(bleed, 35.0)
        self.assertLess(bleed, 65.0)


if __name__ == "__main__":
    unittest.main()
