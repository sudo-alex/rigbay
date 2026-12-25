"""Cross-platform network throughput & local services collector (/proc on Linux, psutil on Windows/macOS)."""

from __future__ import annotations

import logging
import re
import socket
import struct
import sys
import time
from dataclasses import dataclass, field
from pathlib import Path

import psutil

logger = logging.getLogger(__name__)

SKIP_IFACE_PREFIXES = (
    "docker",
    "veth",
    "br-",
    "virbr",
    "cni",
    "flannel",
    "cali",
    "kube",
    "utun",
    "awdl",
    "llw",
    "anpi",
    "gif",
    "stf",
    "bridge",
    "loopback",
    "isatap",
    "teredo",
    "vethernet (wsl)",
    "pseudo-interface",
)

KNOWN_LOCAL_SERVICES: dict[int, tuple[str, str]] = {
    22: ("SSH", "SYS"),
    80: ("HTTP", "WEB"),
    443: ("HTTPS", "WEB"),
    3000: ("WEB-UI", "WEB"),
    5000: ("API", "DEV"),
    5173: ("VITE", "DEV"),
    5432: ("POSTGRES", "DB"),
    6379: ("REDIS", "DB"),
    8000: ("vLLM/MCP", "LLM"),
    8001: ("vLLM", "LLM"),
    8080: ("LLM-GW", "LLM"),
    8081: ("WEB-MCP", "DEV"),
    8888: ("JUPYTER", "DEV"),
    9090: ("PROM", "SYS"),
    11434: ("OLLAMA", "LLM"),
}


@dataclass
class InterfaceMetrics:
    name: str
    rx_mbps: float = 0.0
    tx_mbps: float = 0.0
    rx_bytes_s: float = 0.0
    tx_bytes_s: float = 0.0
    link_mbps: int | None = None
    is_up: bool = True


@dataclass
class ListeningService:
    port: int
    label: str
    addr: str       # "127.0.0.1" | "0.0.0.0" | "::1" | "::"
    category: str   # "LLM" | "DEV" | "WEB" | "DB" | "SYS"


@dataclass
class NetworkSnapshot:
    interfaces: list[InterfaceMetrics] = field(default_factory=list)
    primary_iface: str = ""
    total_rx_mbps: float = 0.0
    total_tx_mbps: float = 0.0
    services: list[ListeningService] = field(default_factory=list)


_LO_NUM_RE = re.compile(r"^lo\d+$")
_SVC_CAT_RANK = {"LLM": 0, "DEV": 1, "WEB": 2, "DB": 3, "SYS": 4}


def _is_skipped_iface(name: str) -> bool:
    low = name.strip().lower()
    if low == "lo" or _LO_NUM_RE.match(low) or "loopback" in low:
        return True
    return any(low == p or low.startswith(p) for p in SKIP_IFACE_PREFIXES)


def parse_proc_net_dev(text: str) -> dict[str, tuple[int, int]]:
    """Parse /proc/net/dev into {iface: (rx_bytes, tx_bytes)} for non-virtual interfaces."""
    out: dict[str, tuple[int, int]] = {}
    for line in text.splitlines()[2:]:
        if ":" not in line:
            continue
        iface_raw, rest = line.split(":", 1)
        iface = iface_raw.strip()
        if not iface or _is_skipped_iface(iface):
            continue
        cols = rest.split()
        if len(cols) < 10:
            continue
        try:
            out[iface] = (int(cols[0]), int(cols[8]))
        except ValueError:
            continue
    return out


def _decode_ipv4_hex(hex_ip: str) -> str:
    if len(hex_ip) != 8:
        return "0.0.0.0"
    try:
        return socket.inet_ntoa(struct.pack("=I", int(hex_ip, 16)))
    except (ValueError, OSError, struct.error):
        return "0.0.0.0"


def _decode_ipv6_hex(hex_ip: str) -> str:
    if len(hex_ip) != 32:
        return "::"
    try:
        words = struct.unpack(">4I", bytes.fromhex(hex_ip))
        return socket.inet_ntop(socket.AF_INET6, struct.pack("=4I", *words))
    except (ValueError, OSError, struct.error):
        return "::"


def parse_proc_net_tcp(text: str, ipv6: bool = False) -> list[tuple[int, str]]:
    """Parse /proc/net/tcp or /proc/net/tcp6 for TCP_LISTEN (0A) sockets -> [(port, addr)]."""
    out: list[tuple[int, str]] = []
    for line in text.splitlines()[1:]:
        cols = line.split()
        if len(cols) < 4 or cols[3].upper() != "0A" or ":" not in cols[1]:
            continue
        ip_hex, port_hex = cols[1].rsplit(":", 1)
        try:
            port = int(port_hex, 16)
        except ValueError:
            continue
        addr = _decode_ipv6_hex(ip_hex) if ipv6 else _decode_ipv4_hex(ip_hex)
        out.append((port, addr))
    return out


def _read_sys_str(path: str) -> str:
    try:
        return Path(path).read_text(encoding="utf-8", errors="ignore").strip()
    except OSError:
        return ""


def _read_linux_sockets() -> list[tuple[int, str]]:
    sockets: list[tuple[int, str]] = []
    for path, is_v6 in (("/proc/net/tcp", False), ("/proc/net/tcp6", True)):
        try:
            txt = Path(path).read_text(encoding="utf-8", errors="ignore")
            sockets.extend(parse_proc_net_tcp(txt, ipv6=is_v6))
        except OSError:
            continue
    return sockets


def _read_psutil_sockets() -> list[tuple[int, str]]:
    sockets: list[tuple[int, str]] = []
    try:
        for conn in psutil.net_connections(kind="tcp"):
            if conn.status == psutil.CONN_LISTEN and conn.laddr:
                sockets.append((int(conn.laddr.port), str(conn.laddr.ip or "0.0.0.0")))
    except (psutil.Error, OSError, ValueError, TypeError) as exc:
        logger.debug("psutil.net_connections failed: %s", exc)
    return sockets


class NetworkCollector:
    """Zero-subprocess live NIC throughput (Mbps) and listening local service detector."""

    def __init__(self) -> None:
        self._prev: dict[str, tuple[int, int]] = {}
        self._prev_ts: float = 0.0
        self._last_svc_ts: float = -10.0
        self._svc_sampled: bool = False
        self._cached_svcs: list[ListeningService] = []
        self._last_link_ts: float = -10.0
        self._links_sampled: bool = False
        self._cached_links: dict[str, tuple[bool, int | None]] = {}
        self._prev = self._read_dev()
        self._prev_ts = time.monotonic()

    def _read_dev(self) -> dict[str, tuple[int, int]]:
        if sys.platform.startswith("linux"):
            try:
                raw = Path("/proc/net/dev").read_text(encoding="utf-8", errors="ignore")
                return parse_proc_net_dev(raw)
            except OSError:
                return {}
        out: dict[str, tuple[int, int]] = {}
        try:
            counters = psutil.net_io_counters(pernic=True) or {}
            for name, c in counters.items():
                if name and not _is_skipped_iface(name):
                    out[name] = (int(c.bytes_recv), int(c.bytes_sent))
        except (psutil.Error, OSError, ValueError, TypeError) as exc:
            logger.debug("psutil.net_io_counters failed: %s", exc)
        return out

    def _sample_services(self) -> list[ListeningService]:
        now = time.monotonic()
        if self._svc_sampled and (now - self._last_svc_ts) < 4.0:
            return self._cached_svcs
        self._last_svc_ts = now
        self._svc_sampled = True

        sockets = _read_linux_sockets() if sys.platform.startswith("linux") else _read_psutil_sockets()
        by_port: dict[int, ListeningService] = {}
        for port, addr in sockets:
            if port not in KNOWN_LOCAL_SERVICES:
                continue
            lbl, cat = KNOWN_LOCAL_SERVICES[port]
            if port not in by_port or by_port[port].addr.startswith(":"):
                by_port[port] = ListeningService(port=port, label=lbl, addr=addr, category=cat)

        svcs = sorted(by_port.values(), key=lambda s: (_SVC_CAT_RANK.get(s.category, 9), s.port))
        self._cached_svcs = svcs
        return svcs

    def _refresh_link_states(self, cur: dict[str, tuple[int, int]], now: float) -> None:
        if self._links_sampled and (now - self._last_link_ts) < 4.0:
            return
        links: dict[str, tuple[bool, int | None]] = {}
        if sys.platform.startswith("linux"):
            for name in cur:
                oper = _read_sys_str(f"/sys/class/net/{name}/operstate").lower()
                spd_s = _read_sys_str(f"/sys/class/net/{name}/speed")
                link_mbps = int(spd_s) if (spd_s.isdigit() and 0 < int(spd_s) < 1_000_000) else None
                links[name] = (oper in ("up", "unknown", ""), link_mbps)
        else:
            try:
                for name, st in (psutil.net_if_stats() or {}).items():
                    sp = int(st.speed)
                    links[name] = (bool(st.isup), sp if 0 < sp < 1_000_000 else None)
            except (psutil.Error, OSError, ValueError, TypeError) as exc:
                logger.debug("psutil.net_if_stats failed: %s", exc)
        self._cached_links = links
        self._last_link_ts = now
        self._links_sampled = True

    def _build_interface_metric(self, name: str, rx_b: int, tx_b: int, dt: float) -> InterfaceMetrics:
        prev = self._prev.get(name)
        rx_bs = tx_bs = 0.0
        if prev is not None and self._prev_ts > 0:
            rx_bs = max(0, rx_b - prev[0]) / dt
            tx_bs = max(0, tx_b - prev[1]) / dt
        is_up, link_mbps = self._cached_links.get(name, (True, None))
        return InterfaceMetrics(
            name=name,
            rx_mbps=(rx_bs * 8.0) / 1_000_000.0,
            tx_mbps=(tx_bs * 8.0) / 1_000_000.0,
            rx_bytes_s=rx_bs,
            tx_bytes_s=tx_bs,
            link_mbps=link_mbps,
            is_up=is_up,
        )

    def sample(self) -> NetworkSnapshot:
        now = time.monotonic()
        dt = max(0.05, now - self._prev_ts)
        cur = self._read_dev()
        self._refresh_link_states(cur, now)

        ifaces = [self._build_interface_metric(name, *cur[name], dt) for name in sorted(cur.keys())]
        tot_rx = sum(m.rx_mbps for m in ifaces)
        tot_tx = sum(m.tx_mbps for m in ifaces)
        self._prev = cur
        self._prev_ts = now

        ifaces.sort(
            key=lambda x: (
                0 if x.is_up else 1,
                -(x.rx_mbps + x.tx_mbps),
                -(x.link_mbps or 0),
                x.name,
            )
        )
        return NetworkSnapshot(
            interfaces=ifaces,
            primary_iface=ifaces[0].name if ifaces else "",
            total_rx_mbps=tot_rx,
            total_tx_mbps=tot_tx,
            services=self._sample_services(),
        )
