# Contributing to Rigbay

Thanks for your interest in contributing to **Rigbay**!

## Development Setup

```bash
git clone https://github.com/sudo-alex/rigbay.git
cd rigbay

# Option A: Use system PyQt6 + psutil (fastest on Ubuntu/Debian/Fedora/Arch)
python3 -m venv --system-site-packages .venv
source .venv/bin/activate
pip install --no-build-isolation --no-deps -e .

# Option B: Standalone venv with PyPI wheels
python3 -m venv .venv
source .venv/bin/activate
pip install -e .
```

## Running Tests & Verification

```bash
# Unit & headless UI test suite
QT_QPA_PLATFORM=offscreen python3 -m unittest discover -s tests -v

# Headless transparency & click-collapse verification
rigbay-verify --offline --out /tmp/rigbay-verify-offline

# Live desktop pixel-truth verification (X11 or Wayland)
rigbay-verify --live --out /tmp/rigbay-verify
```

## Design Principles
- **Keep it Conky-light**: Avoid spawning per-tick subprocesses; read `/proc`, `/sys`, and NVML (`ctypes`) directly.
- **Keep it Wayland-safe**: Never call `libX11` unless `rigbay.x11_effects._x11_active()` is `True`.
- **Keep compatibility broad**: Support Python 3.10+ and PyQt6 6.4+ (Ubuntu 24.04 LTS baseline).
- **Keep destructive actions out of the default UI**: Space reclaim and cleanup features remain strictly read-only (`[COPY CMD]`), and process termination requires explicit confirmation.
