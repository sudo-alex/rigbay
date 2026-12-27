<div align="center">

# RIGBAY

**Lightweight, auto-generated desktop telemetry HUD for Linux, Windows, and macOS.**  
*Built for multi-GPU local LLMs, VFX/3D DCC workstations, high-core CPUs, and desktop ricing.*

[![CI](https://github.com/sudo-alex/rigbay/actions/workflows/ci.yml/badge.svg)](https://github.com/sudo-alex/rigbay/actions/workflows/ci.yml)
[![PyPI](https://img.shields.io/pypi/v/rigbay.svg)](https://pypi.org/project/rigbay/)
[![Python 3.10+](https://img.shields.io/badge/python-3.10%2B-blue.svg)](https://pypi.org/project/rigbay/)
[![License: MIT](https://img.shields.io/badge/license-MIT-52ffa8.svg)](LICENSE)

<br/>

![Rigbay Hero Designs — Alien Romulus CRT, NERV MAGI, Star Trek LCARS, Braun OP-1 Studio](https://raw.githubusercontent.com/sudo-alex/rigbay/main/docs/screenshots/hero_showcase.png)

![Rigbay Studio Designs — Fallout Pip-Boy, Nothing Dot-Matrix, Swiss E-Ink, Cyberdeck Glass](https://raw.githubusercontent.com/sudo-alex/rigbay/main/docs/screenshots/studio_showcase.png)

![Rigbay Slim 42px Edge Dock Bar](https://raw.githubusercontent.com/sudo-alex/rigbay/main/docs/screenshots/dock_bar.png)

</div>

---

## Features

- **Conky-light & auto-generated**: Auto-detects your GPUs, CPUs, drives, thermals, and batteries on launch — under 1 ms per 1-second tick with zero per-tick subprocesses.
- **8 UI designs + 12 palettes**: Alien Romulus CRT, NERV MAGI, Star Trek LCARS, Braun OP-1, Fallout Pip-Boy, Nothing Dot-Matrix, Swiss E-Ink (light mode), and Cyberdeck Glass.
- **Multi-GPU & local LLMs**: NVIDIA (NVML), AMD (`amdgpu`), and Apple Silicon GPU telemetry alongside live `tok/s` and KV-cache metrics for vLLM, llama-swap, llama.cpp, and Ollama.
- **VFX / 3D DCC & high-core CPUs**: Tracks Nuke, Houdini, Unreal, Blender, Maya, and Resolve workloads + scratch caches, plus `htop` per-core bars and a 256-core heatmap.
- **Flexible HUD**: Collapsible modules, custom views, slim 42px Edge Dock Bar, clean `Off / Glass / Window` transparency, custom backgrounds, and system tray.
- **Cross-platform**: Linux (Wayland & X11), Windows (NVML, DWM Acrylic, Ghost Mode, optional LibreHardwareMonitor temps/fans), and macOS (Metal GPU & Quartz glass).

---

## Install

### PyPI (Linux, Windows, macOS)

```bash
pipx install rigbay        # or: pip install rigbay
rigbay                     # Windows windowless: rigbayw
rigbay --install-desktop --autostart
```

### Prebuilt Downloads

Grab ready-to-run builds from [GitHub Releases](https://github.com/sudo-alex/rigbay/releases):
- **Windows (no Python needed)**: Extract `rigbay-v*-windows-x64.zip` and run `rigbay.exe`.
- **Ubuntu / Debian**: `sudo apt install ./rigbay_*_all.deb`

### From Source

```bash
git clone https://github.com/sudo-alex/rigbay.git && cd rigbay
pip install .
rigbay
```

---

## Quick Usage

```bash
rigbay --design lcars               # romulus | nerv | lcars | braun | fallout | dotmatrix | eink | cyberdeck
rigbay --profile "LLM OPS"          # One-click composite profile (LLM OPS, DCC WORKSTATION, GAMING HUD, ...)
rigbay --bar                        # Slim 42px horizontal Edge Dock Bar
rigbay --opaque                     # 100% solid opaque mode
rigbay --cpu-view heat              # 2D core heatmap (htop | heat | eq)
```

**Shortcuts**: `/` or `Ctrl+K` Command Palette · `?` Help · `D` Design · `M` Palette · `B` Edge Bar · `1–5` Views · `E` Expand/Collapse · `T` Top/Float/Desktop · `L` Lock · `+`/`-` Opacity

---

## Platform Notes

- **Linux (Wayland / X11)**: Native glass works out of the box on Wayland. On KDE Wayland, add a KWin Window Rule matching class `rigbay` to force Always-on-Top and remember window position.
- **Windows**: Runs without admin rights. For CPU, motherboard, NVMe temps and fan RPMs, download [LibreHardwareMonitor (Releases)](https://github.com/LibreHardwareMonitor/LibreHardwareMonitor/releases), open **Options → Remote Web Server → Run** (default port `8085`), and Rigbay detects it automatically (also accessible inside Rigbay via **RMB → Display & Speed → Setup Windows Temps & Fans**).
- **macOS**: Native Quartz transparency, zero-sudo Apple Silicon / Metal GPU telemetry, and `rigbay --install-desktop` creating a native `~/Applications/Rigbay.app` bundle for Spotlight and Dock (add `--autostart` for login LaunchAgent).

---

## License

MIT © [Alexander Chavez](LICENSE)
