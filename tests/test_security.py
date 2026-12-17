"""Security hardening regression tests for Rigbay (Phase 1: S1-S6)."""

from __future__ import annotations

from http.server import BaseHTTPRequestHandler, HTTPServer
import os
import threading
import unittest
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


if __name__ == "__main__":
    unittest.main()
