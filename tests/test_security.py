"""Security hardening regression tests for Rigbay (Phase 1: S1-S6)."""

from __future__ import annotations

import os
import threading
import unittest
from http.server import BaseHTTPRequestHandler, HTTPServer
from unittest.mock import patch

from rigbay.collectors.llm import LlmCollector


class TestPhase1Security(unittest.TestCase):
    def test_s1_llm_api_key_origin_scoping_env_and_redirect_block(self) -> None:
        """Bearer key is sent ONLY to explicit (scheme, host, port), never to other local ports or redirects."""
        seen_a: list[str | None] = []
        seen_b: list[str | None] = []
        redirect_target = {"url": ""}

        class _HandlerA(BaseHTTPRequestHandler):
            def do_GET(self) -> None:  # noqa: N802
                seen_a.append(self.headers.get("Authorization"))
                if self.path == "/redirect":
                    self.send_response(302)
                    self.send_header("Location", redirect_target["url"])
                    self.end_headers()
                    return
                body = b"vllm:generation_tokens_total 42\n"
                self.send_response(200)
                self.send_header("Content-Type", "text/plain")
                self.send_header("Content-Length", str(len(body)))
                self.end_headers()
                self.wfile.write(body)

            def log_message(self, format, *args) -> None:  # noqa: A002
                pass

        class _HandlerB(BaseHTTPRequestHandler):
            def do_GET(self) -> None:  # noqa: N802
                seen_b.append(self.headers.get("Authorization"))
                body = b"vllm:generation_tokens_total 7\n"
                self.send_response(200)
                self.send_header("Content-Type", "text/plain")
                self.send_header("Content-Length", str(len(body)))
                self.end_headers()
                self.wfile.write(body)

            def log_message(self, format, *args) -> None:  # noqa: A002
                pass

        srv_a = HTTPServer(("127.0.0.1", 0), _HandlerA)
        srv_b = HTTPServer(("127.0.0.1", 0), _HandlerB)
        port_a = srv_a.server_address[1]
        port_b = srv_b.server_address[1]
        redirect_target["url"] = f"http://127.0.0.1:{port_b}/metrics"

        ta = threading.Thread(target=srv_a.serve_forever, daemon=True)
        tb = threading.Thread(target=srv_b.serve_forever, daemon=True)
        ta.start()
        tb.start()
        try:
            # 1) Explicit endpoint = port A -> port A gets key, port B does NOT
            col = LlmCollector(
                endpoint=f"http://127.0.0.1:{port_a}",
                api_key="super-secret-token",
                auto_start=False,
            )
            code_a, _ = col._http_get(f"http://127.0.0.1:{port_a}/metrics")
            code_b, _ = col._http_get(f"http://127.0.0.1:{port_b}/metrics")
            self.assertEqual(code_a, 200)
            self.assertEqual(code_b, 200)
            self.assertEqual(seen_a[-1], "Bearer super-secret-token")
            self.assertIsNone(seen_b[-1], "Unrelated local port must NEVER receive Bearer token")

            # 2) Redirect from configured port A to port B must NOT follow or leak header
            prev_b = len(seen_b)
            code_redir, _ = col._http_get(f"http://127.0.0.1:{port_a}/redirect")
            self.assertEqual(code_redir, 302)
            self.assertEqual(len(seen_b), prev_b, "302 redirect must not be followed to another port")

            # 3) No explicit endpoint -> NO key sent even to loopback
            col_no_ep = LlmCollector(endpoint="", api_key="super-secret-token", auto_start=False)
            col_no_ep._http_get(f"http://127.0.0.1:{port_a}/metrics")
            self.assertIsNone(seen_a[-1], "No key may be sent when explicit endpoint is empty")

            # 4) Generic LLM_API_KEY env var is ignored; RIGBAY_LLM_API_KEY is respected
            with patch.dict(os.environ, {"LLM_API_KEY": "leaked-generic-key", "RIGBAY_LLM_API_KEY": ""}, clear=False):
                col_generic = LlmCollector(endpoint=f"http://127.0.0.1:{port_a}", api_key="", auto_start=False)
                col_generic._http_get(f"http://127.0.0.1:{port_a}/metrics")
                self.assertIsNone(seen_a[-1], "Generic LLM_API_KEY env var must be ignored")
                col_generic.configure(endpoint=f"http://127.0.0.1:{port_a}", api_key="")
                col_generic._http_get(f"http://127.0.0.1:{port_a}/metrics")
                self.assertIsNone(seen_a[-1], "configure() must also ignore LLM_API_KEY")

            with patch.dict(os.environ, {"RIGBAY_LLM_API_KEY": "rigbay-only-key"}, clear=False):
                col_env = LlmCollector(endpoint=f"http://127.0.0.1:{port_a}", api_key="", auto_start=False)
                col_env._http_get(f"http://127.0.0.1:{port_a}/metrics")
                self.assertEqual(seen_a[-1], "Bearer rigbay-only-key")
        finally:
            srv_a.shutdown()
            srv_b.shutdown()
            srv_a.server_close()
            srv_b.server_close()

    def test_s2_safe_rm_allowlist_and_planted_symlink_rejection(self) -> None:
        """safe_glob_dirs and safe_rm_command reject symlinks, foreign owners, and non-cache paths."""
        import tempfile
        from pathlib import Path
        from types import SimpleNamespace

        from rigbay.collectors.dcc import safe_glob_dirs, safe_rm_command

        with tempfile.TemporaryDirectory() as td:
            root = Path(td)
            victim = root / "victim_projects"
            victim.mkdir()
            legit = root / "nuke-u1000"
            legit.mkdir()
            planted = root / "nuke-evil"
            nested_target = victim / "subcache"
            nested_target.mkdir()
            symlink_created = False
            if hasattr(os, "symlink"):
                try:
                    os.symlink(victim, planted)
                    symlink_created = True
                except OSError:
                    symlink_created = False

            # 1) safe_glob_dirs skips planted symlinks and keeps genuine subdirectories inside root
            hits = safe_glob_dirs(root, "nuke*")
            self.assertEqual([Path(h).name for h in hits], ["nuke-u1000"])

            # 2) safe_rm_command rejects planted symlinks directly, with trailing slash, and as intermediate parent
            if symlink_created:
                self.assertIsNone(safe_rm_command(planted))
                self.assertIsNone(safe_rm_command(f"{planted}{os.sep}"))
                self.assertIsNone(safe_rm_command(planted / "subcache"))

            # 3) safe_rm_command rejects arbitrary non-cache directories (allow-list enforcement)
            self.assertIsNone(safe_rm_command(Path.home() / "Documents" / "projects"))
            self.assertIsNone(safe_rm_command("/etc/systemd/system"))

            # 4) safe_rm_command accepts valid cache subdir inside allow-listed temp root and quotes spaces
            spaced = root / "nuke cache dir"
            spaced.mkdir()
            cmd = safe_rm_command(spaced, contents_only=True)
            self.assertIsNotNone(cmd)
            self.assertIn("nuke cache dir", cmd or "")

            # 5) Foreign UID check skips entries owned by another user on POSIX
            if hasattr(os, "getuid"):
                real_lstat = os.lstat

                def _fake_foreign_lstat(p):
                    st = real_lstat(p)
                    if Path(p).name == "nuke-u1000":
                        return SimpleNamespace(st_mode=st.st_mode, st_uid=os.getuid() + 1)
                    return st

                with patch("rigbay.collectors.dcc.os.lstat", side_effect=_fake_foreign_lstat):
                    self.assertNotIn(str(legit.resolve()), safe_glob_dirs(root, "nuke*"))
                    self.assertIsNone(safe_rm_command(legit))

    def test_s3_config_0600_atomic_create_0700_dir_and_password_key_prompt(self) -> None:
        """Config dir is created 0700, saves stay 0600 (never 0644), and API key dialog uses Password mode with empty prefill."""
        import stat
        import sys
        import tempfile
        from pathlib import Path

        from PyQt6.QtWidgets import QApplication, QLineEdit

        from rigbay.config import RigbayConfig
        from rigbay.ui.main_window import RigbayWindow

        with tempfile.TemporaryDirectory() as td:
            cfg_dir = Path(td) / "new_rigbay_dir"
            cfg_file = cfg_dir / "config.json"

            # Save without secret -> still 0600, newly created dir is 0700
            cfg = RigbayConfig(llm_api_key="", _ephemeral=True)
            cfg.save(cfg_file)
            if sys.platform != "win32":
                self.assertEqual(stat.S_IMODE(cfg_dir.stat().st_mode), 0o700)
                self.assertEqual(stat.S_IMODE(cfg_file.stat().st_mode), 0o600)

            # Save with secret -> still 0600
            cfg.llm_api_key = "sk-top-secret"
            cfg.save(cfg_file)
            if sys.platform != "win32":
                self.assertEqual(stat.S_IMODE(cfg_file.stat().st_mode), 0o600)

        # Password echo mode + empty initial text on API key dialog
        app = QApplication.instance() or QApplication([])
        wcfg = RigbayConfig(
            show_tray=False,
            kwin_blur=False,
            boot_animation=False,
            llm_endpoint="http://127.0.0.1:8000",
            llm_api_key="existing-secret-key",
            _ephemeral=True,
        )
        win = RigbayWindow(wcfg)
        try:
            calls: list[tuple[tuple, dict]] = []

            def _fake_get_text(*args, **kwargs):
                calls.append((args, kwargs))
                if len(calls) == 1:
                    return ("http://127.0.0.1:8000", True)
                return ("new-secret", True)

            with patch("rigbay.ui.main_window.QInputDialog.getText", side_effect=_fake_get_text):
                win.set_llm_api_key_prompt()

            self.assertEqual(len(calls), 2)
            key_kwargs = calls[1][1]
            self.assertEqual(key_kwargs.get("echo"), QLineEdit.EchoMode.Password)
            self.assertEqual(key_kwargs.get("text"), "")
            self.assertEqual(win._cfg.llm_api_key, "new-secret")
        finally:
            win._quitting = True
            win.close()
            app.processEvents()

    def test_s4_single_instance_ipc_socket_private_path_and_stale_recovery(self) -> None:
        """POSIX single-instance socket uses private 0700 dir (not shared /tmp), enforces <=100B, and recovers stale files."""
        import stat
        import sys
        import tempfile
        from pathlib import Path

        from PyQt6.QtNetwork import QLocalServer
        from PyQt6.QtWidgets import QApplication

        from rigbay.__main__ import _resolve_ipc_server_name

        if sys.platform == "win32":
            name = _resolve_ipc_server_name()
            self.assertTrue(name.startswith("rigbay-ipc-"))
            return

        with tempfile.TemporaryDirectory() as td:
            root = Path(td)
            good_rt = root / "rt"
            good_rt.mkdir(mode=0o700)
            os.chmod(good_rt, 0o700)
            cfg_home = root / "cfg"
            cfg_home.mkdir(mode=0o700)

            # 1) Valid 0700 XDG_RUNTIME_DIR is preferred
            with patch.dict(os.environ, {"XDG_RUNTIME_DIR": str(good_rt), "XDG_CONFIG_HOME": str(cfg_home)}, clear=False):
                sock = _resolve_ipc_server_name()
            self.assertTrue(os.path.isabs(sock))
            self.assertTrue(sock.startswith(str(good_rt)))
            self.assertEqual(stat.S_IMODE(Path(sock).parent.stat().st_mode), 0o700)
            self.assertLessEqual(len(sock.encode("utf-8")), 100)

            # 2) World-readable XDG_RUNTIME_DIR is rejected -> falls back to 0700 config_dir()
            bad_rt = root / "bad_rt"
            bad_rt.mkdir(mode=0o755)
            os.chmod(bad_rt, 0o755)
            with patch.dict(os.environ, {"XDG_RUNTIME_DIR": str(bad_rt), "XDG_CONFIG_HOME": str(cfg_home)}, clear=False):
                sock_fb = _resolve_ipc_server_name()
            self.assertTrue(sock_fb.startswith(str(cfg_home / "rigbay")))
            self.assertEqual(stat.S_IMODE(Path(sock_fb).parent.stat().st_mode), 0o700)

            # 3) Overly long runtime/config paths (>100 bytes) fall back safely within sun_path cap
            long_seg = "a" * 90
            long_rt = root / long_seg / "rt"
            long_rt.mkdir(parents=True, mode=0o700)
            os.chmod(long_rt, 0o700)
            with patch.dict(os.environ, {"XDG_RUNTIME_DIR": str(long_rt), "XDG_CONFIG_HOME": str(long_rt)}, clear=False):
                sock_short = _resolve_ipc_server_name()
            self.assertLessEqual(len(sock_short.encode("utf-8")), 100)
            self.assertEqual(stat.S_IMODE(Path(sock_short).parent.stat().st_mode), 0o700)

            # 4) Stale socket file is cleaned up via removeServer and listen() succeeds
            _ = QApplication.instance() or QApplication([])
            stale = Path(sock)
            stale.write_text("stale", encoding="utf-8")
            QLocalServer.removeServer(sock)
            srv = QLocalServer()
            srv.setSocketOptions(QLocalServer.SocketOption.UserAccessOption)
            try:
                self.assertTrue(srv.listen(sock))
            finally:
                srv.close()
                QLocalServer.removeServer(sock)

    def test_s5_workflows_least_privilege_and_sha_pinning(self) -> None:
        """GitHub Actions workflows enforce top-level contents: read and pin every action to a 40-char commit SHA."""
        import re
        from pathlib import Path

        wf_dir = Path(__file__).resolve().parent.parent / ".github" / "workflows"
        files = sorted(wf_dir.glob("*.yml"))
        self.assertGreaterEqual(len(files), 2)
        sha_re = re.compile(r"uses:\s+[\w.-]+/[\w.-]+(?:/.+)?@([0-9a-f]{40})\b")
        any_uses_re = re.compile(r"uses:\s+(\S+)")

        for wf in files:
            text = wf.read_text(encoding="utf-8")
            # Top-level permissions before `jobs:` must exist and must not grant write
            top_section = text.split("\njobs:", 1)[0]
            self.assertIn("permissions:\n  contents: read", top_section, f"{wf.name} must set top-level contents: read")
            self.assertNotIn(": write", top_section, f"{wf.name} must not grant write scopes at top level")
            for ln in text.splitlines():
                m = any_uses_re.search(ln)
                if m:
                    self.assertRegex(ln, sha_re, f"{wf.name} action not pinned to 40-char SHA: {ln.strip()}")

    def test_s6_https_endpoint_scheme_preserved_and_install_sh_xdg_quoting(self) -> None:
        """Explicit https:// LLM endpoint keeps https:// (never downgraded to http://) and install.sh quotes Exec= + honors XDG."""
        import subprocess
        import sys
        import tempfile
        from pathlib import Path

        # 1) Explicit https:// endpoint stays https:// in LlmMetrics.endpoint
        col = LlmCollector(endpoint="https://llm.internal:8443", auto_start=False)

        def _fake_get(url: str, timeout: float = 0.35) -> tuple[int, str]:
            if url == "https://llm.internal:8443/metrics":
                return 200, "vllm:generation_tokens_total 100\n"
            return 0, ""

        with patch.object(col, "_http_get", side_effect=_fake_get), patch(
            "rigbay.collectors.llm._discover_llm_ports_from_proc", return_value=[]
        ):
            snap = col.probe_once()
        self.assertTrue(snap.active)
        self.assertTrue(snap.endpoint.startswith("https://"), f"Expected https:// preserved, got {snap.endpoint!r}")

        # 2) install.sh honours XDG_DATA_HOME / XDG_CONFIG_HOME and quotes Exec= when HOME has spaces
        if sys.platform != "win32":
            repo = Path(__file__).resolve().parent.parent
            inst = repo / "install.sh"
            self.assertEqual(subprocess.run(["bash", "-n", str(inst)], check=False).returncode, 0)
            with tempfile.TemporaryDirectory() as td:
                fake_home = Path(td) / "My User Home"
                fake_home.mkdir()
                xdg_data = Path(td) / "xdg data"
                xdg_cfg = Path(td) / "xdg cfg"
                env = dict(os.environ)
                env["HOME"] = str(fake_home)
                env["XDG_DATA_HOME"] = str(xdg_data)
                env["XDG_CONFIG_HOME"] = str(xdg_cfg)
                res = subprocess.run(
                    ["bash", str(inst), "--autostart"],
                    env=env,
                    capture_output=True,
                    text=True,
                    check=False,
                )
                self.assertEqual(res.returncode, 0, res.stderr)
                desktop = xdg_data / "applications" / "rigbay.desktop"
                autostart = xdg_cfg / "autostart" / "rigbay.desktop"
                self.assertTrue(desktop.exists())
                self.assertTrue(autostart.exists())
                content = desktop.read_text(encoding="utf-8")
                expected_exec = f'Exec="{fake_home}/.local/bin/rigbay"'
                self.assertIn(expected_exec, content)


if __name__ == "__main__":
    unittest.main()
