"""Non-blocking local LLM telemetry collector (vLLM, llama-swap, llama.cpp, Ollama)."""

from __future__ import annotations

from dataclasses import dataclass
import http.client
import json
import logging
import math
import os
from pathlib import Path
import re
import threading
import time
import urllib.error
import urllib.parse
import urllib.request

import psutil

from .proc_classify import classify_llm_engine_from_args

logger = logging.getLogger(__name__)


@dataclass
class LlmMetrics:
    """Live local LLM inference telemetry snapshot."""

    active: bool = False
    engine: str = ""
    model: str = ""
    endpoint: str = ""
    tok_per_s: float = 0.0
    prompt_tok_per_s: float = 0.0
    kv_cache_pct: float | None = None
    requests_running: int = 0
    requests_waiting: int = 0
    session_peak_tok_s: float = 0.0
    session_total_tokens: int = 0
    status: str = "IDLE"   # "INFERENCING" | "READY" | "IDLE" | "AUTH"
    timestamp: float = 0.0


_PROM_LINE_RE = re.compile(
    r"^([a-zA-Z_:][a-zA-Z0-9_:]*)(?:\{([^}]*)\})?\s+([-+]?(?:\d+\.?\d*|\.\d+)(?:[eE][-+]?\d+)?|NaN|[+-]Inf)\s*$"
)
_MODEL_LABEL_RE = re.compile(r'model_name="([^"]+)"')
_DEFAULT_ENGINE_PORTS = {"vLLM": 8000, "llama.cpp": 8080, "llama-swap": 8080, "Ollama": 11434}
_PROM_RATIO_KEYS = frozenset({
    "vllm:gpu_cache_usage_perc",
    "vllm:kv_cache_usage_perc",
    "llamacpp:kv_cache_usage_ratio",
    "llamacpp:predicted_tokens_seconds",
    "llamacpp:prompt_tokens_seconds",
})
_GENERIC_MODEL_NAMES = frozenset({"", "worker", "default", "model", "local-llm"})


def shorten_model_name(raw: str) -> str:
    """Shorten HuggingFace paths / GGUF filenames to crisp HUD labels."""
    s = raw.strip().strip("/")
    if not s:
        return ""
    if "/" in s:
        s = s.rsplit("/", 1)[-1]
    for suffix in (".gguf", ".safetensors", "-Instruct", "-instruct"):
        if s.endswith(suffix) and len(s) > len(suffix) + 4:
            s = s[: -len(suffix)]
    return s[:28]


def parse_prometheus_metrics(text: str) -> tuple[dict[str, float], str]:
    """
    Parse Prometheus text exposition format into ({metric_name: value}, detected_model_name).
    Counters/gauges with multiple label sets are summed; ratio gauges use max.
    """
    metrics: dict[str, float] = {}
    model_name = ""

    for raw in text.splitlines():
        line = raw.strip()
        if not line or line.startswith("#"):
            continue
        m = _PROM_LINE_RE.match(line)
        if not m:
            continue
        name, labels, val_s = m.group(1), m.group(2) or "", m.group(3)
        if labels and not model_name:
            mm = _MODEL_LABEL_RE.search(labels)
            if mm:
                model_name = mm.group(1)
        try:
            val = float(val_s)
        except ValueError:
            continue
        if not math.isfinite(val):
            continue
        if name in _PROM_RATIO_KEYS:
            metrics[name] = max(metrics.get(name, 0.0), val)
        else:
            metrics[name] = metrics.get(name, 0.0) + val

    return metrics, model_name


def _extract_model_from_args(args: list[str]) -> str:
    """Extract real model name from vllm/llama-server cmdline (--model / -m / `vllm serve <model>`)."""
    for i, tok in enumerate(args):
        if tok in ("--model", "-m", "serve") and i + 1 < len(args) and not args[i + 1].startswith("-"):
            return shorten_model_name(args[i + 1])
        if tok.startswith("--model="):
            return shorten_model_name(tok.split("=", 1)[1])
    return ""


def _safe_int_round(val: float | None) -> int:
    if val is None or not math.isfinite(val):
        return 0
    return int(round(val))


_classify_llm_engine_from_args = classify_llm_engine_from_args


def _collect_procfs_arg_lists(proc_root: Path) -> list[list[str]]:
    arg_lists: list[list[str]] = []
    for entry in proc_root.iterdir():
        if not entry.name.isdigit():
            continue
        try:
            raw = (entry / "cmdline").read_bytes()
        except OSError:
            continue
        if raw:
            args = [a for a in raw.decode("utf-8", errors="ignore").split("\x00") if a]
            if args:
                arg_lists.append(args)
    return arg_lists


def _read_psutil_cmdline(proc: psutil.Process) -> list[str]:
    try:
        args = proc.info.get("cmdline") or []
        return [str(a) for a in args] if args else []
    except (psutil.Error, OSError, ValueError):
        return []


def _collect_proc_arg_lists() -> list[list[str]]:
    proc_root = Path("/proc")
    if proc_root.exists():
        return _collect_procfs_arg_lists(proc_root)
    arg_lists: list[list[str]] = []
    try:
        for p in psutil.process_iter(["cmdline"]):
            args = _read_psutil_cmdline(p)
            if args:
                arg_lists.append(args)
    except (psutil.Error, OSError) as exc:
        logger.debug("Process scan for LLM ports failed: %s", exc)
    return arg_lists


def _extract_port_from_args(args: list[str], engine: str) -> int | None:
    port: int | None = None
    for i, tok in enumerate(args):
        if tok in ("--port", "-p", "--listen-port") and i + 1 < len(args) and args[i + 1].isdigit():
            port = int(args[i + 1])
            break
        if tok.startswith("--port=") and tok.split("=", 1)[1].isdigit():
            port = int(tok.split("=", 1)[1])
            break
        if tok in ("-listen", "--listen") and i + 1 < len(args):
            m = re.search(r":(\d+)$", args[i + 1])
            if m:
                port = int(m.group(1))
                break
        if tok.startswith(("--listen=", "-listen=")):
            m = re.search(r":(\d+)$", tok.split("=", 1)[1])
            if m:
                port = int(m.group(1))
                break
    return port if port is not None else _DEFAULT_ENGINE_PORTS.get(engine)


def _discover_llm_ports_from_proc() -> list[tuple[int, str, str]]:
    """Inspect local running processes for vllm / llama-server / llama-swap / ollama (port, engine, model_hint)."""
    found: list[tuple[int, str, str]] = []
    seen: set[int] = set()
    for args in _collect_proc_arg_lists():
        engine = classify_llm_engine_from_args(args)
        if not engine:
            continue
        port = _extract_port_from_args(args, engine)
        if port and 1024 <= port <= 65535 and port not in seen:
            seen.add(port)
            found.append((port, engine, _extract_model_from_args(args)))
    return found


class _NoRedirectHandler(urllib.request.HTTPRedirectHandler):
    """Block HTTP 3xx redirects so local metric probes can never be redirected to external hosts."""

    def redirect_request(self, req, fp, code, msg, headers, newurl):  # noqa: D401
        return None


def _normalize_explicit_endpoint(raw: str) -> str:
    """Normalize an explicit http/https endpoint URL, returning '' for invalid schemes or malformed URLs."""
    s = (raw or "").strip().rstrip("/")
    if not s:
        return ""
    if "://" not in s:
        s = f"http://{s}"
    try:
        parsed = urllib.parse.urlparse(s)
        scheme = (parsed.scheme or "").lower()
        if scheme not in ("http", "https") or not parsed.hostname:
            return ""
        _ = parsed.port
        return parsed._replace(scheme=scheme).geturl().rstrip("/")
    except ValueError:
        return ""


def _origin_tuple(url: str) -> tuple[str, str, int] | None:
    """Return normalized (scheme, hostname, effective_port) for http/https URLs."""
    try:
        parsed = urllib.parse.urlparse(url)
        scheme = (parsed.scheme or "").lower()
        if scheme not in ("http", "https") or not parsed.hostname:
            return None
        port = parsed.port
    except ValueError:
        return None
    eff_port = port if port is not None else (443 if scheme == "https" else 80)
    return (scheme, parsed.hostname.lower(), eff_port)


def _extract_prom_fields(
    parsed: dict[str, float],
    is_vllm: bool,
) -> tuple[float | None, float | None, float | None, int, int, float | None]:
    if is_vllm:
        gen_total = parsed.get("vllm:generation_tokens_total", parsed.get("vllm:generation_tokens"))
        prompt_total = parsed.get("vllm:prompt_tokens_total", parsed.get("vllm:prompt_tokens"))
        kv_raw = parsed.get("vllm:kv_cache_usage_perc", parsed.get("vllm:gpu_cache_usage_perc"))
        req_run = _safe_int_round(parsed.get("vllm:num_requests_running", 0.0))
        req_wait = _safe_int_round(parsed.get("vllm:num_requests_waiting", 0.0))
        direct_tps = None
    else:
        gen_total = parsed.get("llamacpp:tokens_predicted_total")
        prompt_total = parsed.get("llamacpp:prompt_tokens_total")
        kv_raw = parsed.get("llamacpp:kv_cache_usage_ratio")
        req_run = _safe_int_round(parsed.get("llamacpp:requests_processing", 0.0))
        req_wait = _safe_int_round(parsed.get("llamacpp:requests_deferred", 0.0))
        direct_tps = parsed.get("llamacpp:predicted_tokens_seconds")

    if gen_total is not None and not math.isfinite(gen_total):
        gen_total = None
    if prompt_total is not None and not math.isfinite(prompt_total):
        prompt_total = None
    if direct_tps is not None and not math.isfinite(direct_tps):
        direct_tps = None
    kv_pct: float | None = None
    if kv_raw is not None and math.isfinite(kv_raw):
        kv_pct = max(0.0, min(100.0, kv_raw * 100.0 if kv_raw <= 1.05 else kv_raw))
    return gen_total, prompt_total, kv_pct, req_run, req_wait, direct_tps


class LlmCollector:
    """
    Background non-blocking local LLM metrics collector.
    Probes 127.0.0.1 only (vLLM /metrics, llama.cpp /metrics, llama-swap /running, Ollama /api/ps)
    with tight socket timeouts so Rigbay's UI thread never stalls.
    """

    def __init__(
        self,
        endpoint: str = "",
        api_key: str = "",
        poll_interval_s: float = 1.5,
        auto_start: bool = True,
    ) -> None:
        self._explicit_endpoint = _normalize_explicit_endpoint(endpoint)
        self._api_key = (api_key or os.environ.get("RIGBAY_LLM_API_KEY", "")).strip()
        self._poll_interval = max(0.5, float(poll_interval_s))
        self._lock = threading.Lock()
        self._latest = LlmMetrics()
        self._stop_ev = threading.Event()
        self._wake_ev = threading.Event()
        self._opener = urllib.request.build_opener(urllib.request.ProxyHandler({}), _NoRedirectHandler())
        self._prev_endpoint: str = ""
        self._prev_ts: float = 0.0
        self._prev_gen_tokens: float | None = None
        self._prev_prompt_tokens: float | None = None
        self._session_peak_tok_s: float = 0.0
        self._session_total_tokens: int = 0
        self._cached_model: str = ""
        self._cached_model_ts: float = 0.0
        self._models_fail_until: dict[str, float] = {}
        self._last_discovery_ts: float = 0.0
        self._discovered_ports: list[tuple[int, str, str]] = []
        self._thread: threading.Thread | None = None
        if auto_start:
            self.start()

    def start(self) -> None:
        with self._lock:
            if self._thread is not None and self._thread.is_alive():
                return
            self._stop_ev.clear()
            self._wake_ev.clear()
            self._thread = threading.Thread(target=self._loop, name="rigbay-llm-probe", daemon=True)
            self._thread.start()

    def stop(self) -> None:
        with self._lock:
            self._stop_ev.set()
            self._wake_ev.set()
            t = self._thread
            self._thread = None
        if t is not None and t.is_alive():
            t.join(timeout=0.6)

    def close(self) -> None:
        self.stop()

    def set_poll_interval(self, interval_s: float) -> None:
        with self._lock:
            self._poll_interval = max(0.5, float(interval_s))
        self._wake_ev.set()

    def configure(self, endpoint: str = "", api_key: str = "") -> None:
        with self._lock:
            self._explicit_endpoint = _normalize_explicit_endpoint(endpoint)
            self._api_key = (api_key or os.environ.get("RIGBAY_LLM_API_KEY", "")).strip()

    def sample(self) -> LlmMetrics:
        with self._lock:
            return LlmMetrics(**self._latest.__dict__)

    def _http_get(self, url: str, timeout: float = 0.35) -> tuple[int, str]:
        target_origin = _origin_tuple(url)
        if target_origin is None:
            return 0, ""
        headers = {"Accept": "text/plain, application/json"}
        with self._lock:
            explicit_ep = self._explicit_endpoint
            api_key = self._api_key
        if api_key and explicit_ep:
            explicit_origin = _origin_tuple(explicit_ep)
            if explicit_origin is not None and target_origin == explicit_origin:
                headers["Authorization"] = f"Bearer {api_key}"
        req = urllib.request.Request(url, headers=headers, method="GET")
        try:
            with self._opener.open(req, timeout=timeout) as resp:
                body = resp.read(262_144).decode("utf-8", errors="ignore")
                return int(getattr(resp, "status", 200)), body
        except urllib.error.HTTPError as exc:
            code = int(exc.code)
            exc.close()
            return code, ""
        except (urllib.error.URLError, http.client.HTTPException, OSError, ValueError, TimeoutError) as exc:
            logger.debug("LLM HTTP GET %s failed: %s", url, exc)
            return 0, ""

    @staticmethod
    def _calc_delta_rate(cur_val: float | None, prev_val: float | None, dt: float) -> tuple[float, float]:
        if cur_val is None or prev_val is None:
            return 0.0, 0.0
        delta = cur_val - prev_val
        if not math.isfinite(delta) or delta < 0:
            return 0.0, 0.0
        rate = delta / dt
        return (rate if math.isfinite(rate) else 0.0), delta

    def _update_rate_counters(
        self,
        endpoint_label: str,
        gen_total: float | None,
        prompt_total: float | None,
        direct_tps: float | None,
        req_run: int,
        now: float,
    ) -> tuple[float, float]:
        if endpoint_label != self._prev_endpoint:
            self._prev_endpoint = endpoint_label
            self._prev_gen_tokens = gen_total
            self._prev_prompt_tokens = prompt_total
            self._prev_ts = now
            self._cached_model = ""
            self._cached_model_ts = 0.0
            tok_s = float(direct_tps) if (direct_tps is not None and direct_tps > 0 and req_run > 0) else 0.0
            return tok_s, 0.0

        dt = max(0.1, now - self._prev_ts)
        tok_s, d_gen = self._calc_delta_rate(gen_total, self._prev_gen_tokens, dt)
        if d_gen > 0:
            self._session_total_tokens += _safe_int_round(d_gen)
        elif (gen_total is None or self._prev_gen_tokens is None) and direct_tps is not None and req_run > 0:
            tok_s = max(0.0, float(direct_tps))

        self._session_peak_tok_s = max(self._session_peak_tok_s, tok_s)
        ptok_s, _ = self._calc_delta_rate(prompt_total, self._prev_prompt_tokens, dt)
        self._prev_gen_tokens = gen_total
        self._prev_prompt_tokens = prompt_total
        self._prev_ts = now
        return tok_s, ptok_s

    def _fetch_v1_model_id(self, base_url: str, now: float) -> None:
        code, body = self._http_get(f"{base_url}/v1/models", timeout=0.30)
        if code == 200 and body:
            try:
                items = (json.loads(body)).get("data") or []
                first = items[0] if items and isinstance(items[0], dict) else None
                cand = shorten_model_name(str(first.get("id", ""))) if first else ""
                if cand and cand.lower() not in _GENERIC_MODEL_NAMES:
                    self._cached_model = cand
                    self._cached_model_ts = now
                    self._models_fail_until.pop(base_url, None)
                    return
            except (json.JSONDecodeError, TypeError, ValueError, KeyError, AttributeError) as exc:
                logger.debug("Parsing /v1/models JSON from %s failed: %s", base_url, exc)
        self._models_fail_until[base_url] = now + 30.0

    def _resolve_prom_model(self, model_lbl: str, model_hint: str, base_url: str, now: float) -> str:
        model_name = shorten_model_name(model_lbl)
        if model_name.lower() not in _GENERIC_MODEL_NAMES:
            return model_name
        if model_hint:
            return model_hint
        fail_until = self._models_fail_until.get(base_url, 0.0)
        need_fetch = not self._cached_model or (now - self._cached_model_ts) > 10.0
        if need_fetch and now >= fail_until:
            self._fetch_v1_model_id(base_url, now)
        return self._cached_model or model_name or "LOCAL-LLM"

    def _compute_metrics_from_prom(
        self,
        prom_text: str,
        endpoint_label: str,
        base_url: str,
        engine_hint: str = "",
        model_hint: str = "",
    ) -> LlmMetrics | None:
        parsed, model_lbl = parse_prometheus_metrics(prom_text)
        if not parsed:
            return None
        is_vllm = any(k.startswith("vllm:") for k in parsed)
        is_llamacpp = any(k.startswith("llamacpp:") for k in parsed)
        if not is_vllm and not is_llamacpp:
            return None

        now = time.monotonic()
        engine = "vLLM" if is_vllm else "llama.cpp"
        if engine_hint == "llama-swap":
            engine = f"llama-swap/{engine}"

        gen_total, prompt_total, kv_pct, req_run, req_wait, direct_tps = _extract_prom_fields(parsed, is_vllm)
        tok_s, ptok_s = self._update_rate_counters(endpoint_label, gen_total, prompt_total, direct_tps, req_run, now)
        model_name = self._resolve_prom_model(model_lbl, model_hint, base_url, now)
        status = "INFERENCING" if (req_run > 0 or tok_s >= 0.5) else "READY"
        return LlmMetrics(
            active=True,
            engine=engine,
            model=model_name,
            endpoint=endpoint_label,
            tok_per_s=round(tok_s, 1),
            prompt_tok_per_s=round(ptok_s, 1),
            kv_cache_pct=round(kv_pct, 1) if kv_pct is not None else None,
            requests_running=req_run,
            requests_waiting=req_wait,
            session_peak_tok_s=round(self._session_peak_tok_s, 1),
            session_total_tokens=self._session_total_tokens,
            status=status,
            timestamp=now,
        )

    def _fetch_llama_swap_running_model(self, base_url: str) -> str:
        code, body = self._http_get(f"{base_url}/running", timeout=0.30)
        if code != 200 or not body:
            return ""
        try:
            data = json.loads(body)
            running = data.get("running") if isinstance(data, dict) else data
            if isinstance(running, list) and running:
                first = running[0]
                mname = first.get("model", "") if isinstance(first, dict) else str(first)
                return shorten_model_name(mname)
        except (json.JSONDecodeError, TypeError, ValueError, AttributeError) as exc:
            logger.debug("Parsing llama-swap /running failed: %s", exc)
        return ""

    def _refresh_llama_swap_model(self, base_url: str, m: LlmMetrics) -> None:
        if m.model.lower() not in _GENERIC_MODEL_NAMES:
            return
        now = time.monotonic()
        if not self._cached_model or (now - self._cached_model_ts) > 10.0:
            real_name = self._fetch_llama_swap_running_model(base_url)
            if real_name:
                self._cached_model = real_name
                self._cached_model_ts = now
        if self._cached_model:
            m.model = self._cached_model

    def _probe_llama_swap(self, base_url: str, label: str) -> LlmMetrics | None:
        code, body = self._http_get(f"{base_url}/upstream/worker/metrics", timeout=0.35)
        if code == 200 and body:
            m = self._compute_metrics_from_prom(body, label, base_url, engine_hint="llama-swap")
            if m is not None:
                self._refresh_llama_swap_model(base_url, m)
                return m

        code, body = self._http_get(f"{base_url}/running", timeout=0.30)
        if code == 200 and body:
            mname = self._fetch_llama_swap_running_model(base_url)
            if mname:
                return LlmMetrics(
                    active=True,
                    engine="llama-swap",
                    model=mname,
                    endpoint=label,
                    status="READY",
                    timestamp=time.monotonic(),
                )
        elif code in (401, 403):
            return LlmMetrics(
                active=True,
                engine="llama-swap",
                model="KEY REQUIRED",
                endpoint=label,
                status="AUTH",
                timestamp=time.monotonic(),
            )
        return None

    def _probe_ollama(self, base_url: str, label: str) -> LlmMetrics | None:
        code, body = self._http_get(f"{base_url}/api/ps", timeout=0.30)
        if code != 200 or not body:
            return None
        try:
            models = (json.loads(body)).get("models") or []
        except (json.JSONDecodeError, TypeError, ValueError, AttributeError) as exc:
            logger.debug("Parsing Ollama /api/ps JSON failed: %s", exc)
            return None
        if not models:
            return LlmMetrics(active=True, engine="Ollama", model="IDLE", endpoint=label, status="IDLE", timestamp=time.monotonic())
        first = models[0]
        name = shorten_model_name(str(first.get("name") or first.get("model") or "OLLAMA"))
        return LlmMetrics(active=True, engine="Ollama", model=name, endpoint=label, status="READY", timestamp=time.monotonic())

    def _build_candidate_endpoints(self) -> list[tuple[str, str, str, str]]:
        candidates: list[tuple[str, str, str, str]] = []
        seen_urls: set[str] = set()

        def add(url: str, label: str, hint: str = "", mhint: str = "") -> None:
            if url not in seen_urls:
                seen_urls.add(url)
                candidates.append((url, label, hint, mhint))

        with self._lock:
            explicit_ep = self._explicit_endpoint
        if explicit_ep:
            u = explicit_ep if explicit_ep.startswith(("http://", "https://")) else f"http://{explicit_ep}"
            lbl = u if u.startswith("https://") else u.removeprefix("http://")
            add(u, lbl, "", "")
        for port, eng, mhint in self._discovered_ports:
            add(f"http://127.0.0.1:{port}", f"127.0.0.1:{port}", eng, mhint)
        for port, hint in ((8001, "vLLM"), (8000, "vLLM"), (8080, "llama-swap"), (11434, "Ollama")):
            add(f"http://127.0.0.1:{port}", f"127.0.0.1:{port}", hint, "")
        return candidates

    def _probe_candidate(
        self,
        base_url: str,
        label: str,
        hint: str,
        mhint: str,
        now: float,
    ) -> tuple[LlmMetrics | None, LlmMetrics | None]:
        if hint == "Ollama" or base_url.endswith(":11434"):
            return self._probe_ollama(base_url, label), None

        if hint == "llama-swap" or (not hint and base_url.endswith(":8080")):
            res = self._probe_llama_swap(base_url, label)
            if res is not None:
                if res.status == "AUTH":
                    return None, res
                return res, None

        code, body = self._http_get(f"{base_url}/metrics", timeout=0.35)
        if code == 200 and body:
            res = self._compute_metrics_from_prom(body, label, base_url, engine_hint=hint, model_hint=mhint)
            if res is not None:
                return res, None
        elif code in (401, 403):
            return None, LlmMetrics(
                active=True, engine=hint or "LLM", model="API KEY REQ", endpoint=label, status="AUTH", timestamp=now
            )
        return None, None

    def probe_once(self) -> LlmMetrics:
        """Run one full probe cycle across explicit, process-discovered, and default loopback endpoints."""
        now = time.monotonic()
        if (now - self._last_discovery_ts) > 5.0:
            self._discovered_ports = _discover_llm_ports_from_proc()
            self._last_discovery_ts = now

        auth_fallback: LlmMetrics | None = None
        for base_url, label, hint, mhint in self._build_candidate_endpoints():
            if self._stop_ev.is_set():
                break
            res, auth_res = self._probe_candidate(base_url, label, hint, mhint, now)
            if res is not None:
                return res
            if auth_res is not None and auth_fallback is None:
                auth_fallback = auth_res
        return auth_fallback or LlmMetrics(active=False, status="IDLE", timestamp=now)

    def _loop(self) -> None:
        while not self._stop_ev.is_set():
            try:
                snap = self.probe_once()
                with self._lock:
                    self._latest = snap
            except (urllib.error.URLError, OSError, ValueError, TypeError, RuntimeError) as exc:
                logger.debug("LLM probe loop iteration failed: %s", exc)
            with self._lock:
                wait_s = self._poll_interval
            self._wake_ev.wait(wait_s)
            if not self._stop_ev.is_set():
                self._wake_ev.clear()
