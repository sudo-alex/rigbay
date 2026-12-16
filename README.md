<div align="center">

# RIGBAY

**Conky-light, auto-generated multi-design workstation HUD (Linux · Windows · macOS)**  
*For multi-GPU local LLMs, VFX/3D DCC pipelines, high-core CPUs, gaming, and desktop ricing.*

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

## Why Rigbay?

Most Linux system monitors are either terminal TUIs (`btop`, `nvtop`), heavy Electron apps, or hand-coded Conky scripts you have to rewrite every time you upgrade a GPU or add an NVMe drive.

**Rigbay** auto-discovers your hardware on launch and generates a crisp, pure-QPainter desktop HUD with **zero per-tick subprocesses** — reading NVML (`ctypes`), AMD `amdgpu` sysfs, `/proc/stat`, `/proc/diskstats`, `/sys/class/hwmon`, and local LLM endpoints directly in memory.

- **8 Architectural UI Designs (`D`) + 12 Independent Color Palettes (`M`)**: Switching designs transforms the entire chassis, hero header, section bars, gauges, and dials — not just colors. Includes a dedicated **daylight light-mode** (`Swiss E-Ink Studio`).
- **Multi-GPU & Local LLM Cockpit**: Auto-discovers **NVIDIA** (NVML) and **AMD Radeon** (`amdgpu` sysfs) GPUs alongside **vLLM**, **llama-swap**, **llama.cpp**, and **Ollama** on localhost — showing live model name, dual-trace prefill + decode `tok/s`, session peak `tok/s`, and KV-cache %.
- **VFX / 3D DCC Workstation Mode**: Recognizes **Nuke**, **Houdini / FX / Indie / Hython / Karma XPU / Husk / Mantra**, **Unreal Editor & ShaderCompileWorker storms**, **Blender**, **Maya / Arnold**, **DaVinci Resolve**, **Substance 3D**, **Mari**, and **Katana** — plus tracks Nuke/Houdini/Unreal DDC scratch caches and triggers a pulsing OOM-guard caution banner before Linux kills a sim or comp.
- **htop Per-Core Bars & 256-Core Heatmap (`HTOP | HEAT | EQ`)**: Single-read `/proc/stat` `USR / SYS / IOWait` per-core stacked bars (1/2/4/8 columns) + ultra-dense 2D `HEAT` tile grid with CCD/NUMA group spacing and hover inspection (`C095 94% (U78 S12 W4)`).
- **Slim 42px Edge Dock Bar (`B`) & Composite Profiles**: Collapse the full HUD into a sleek horizontal top/bottom ticker bar with clickable telemetry pills, or switch Design + Palette + View + Opacity + Mode in one click.
- **Collapsible Modules & Custom Views (`1–5`)**: Click any section header to collapse/expand, save your own layouts, inspect disk hotspots & read-only `RECLAIM` space cleanup commands (old Ubuntu/Debian kernels, APT/Pip/UV caches, DCC caches), and browse installed packages (`APT`, `Snap`, `Flatpak`, `RPM`, `Pacman`, `pip`, `Cargo`, `npm`).
- **Cross-Platform (Linux Primary · Windows Tier-1 · macOS Tier-2)**:
  - **Linux**: Zero-subprocess `/proc`, `/sys/class/hwmon`, `amdgpu` sysfs, `libnvidia-ml.so.1`, Wayland & X11 transparency, APT/Snap/Flatpak/RPM/Pacman.
  - **Windows**: Full NVIDIA telemetry via `nvml.dll` (zero admin/dependencies), AMD/Intel registry fallback, optional **LibreHardwareMonitor** (`127.0.0.1:8085`) auto-detection for CPU/motherboard/NVMe temps & fans, Windows 11 DWM Acrylic blur, click-through Ghost Mode, Start Menu & Startup integration, plus portable `rigbay.exe` `.zip` releases.
  - **macOS**: Zero-sudo Apple Silicon / Metal GPU telemetry (`IOAccelerator`), native Quartz ARGB glass, Homebrew & `/Applications` package inventory, and LaunchAgent autostart.

---

## Install

### Option 1: PyPI via `pipx` or `uv` (Recommended — Linux, Windows, macOS)

```bash
# Using pipx or uv (all OSes)
pipx install rigbay
# or: uv tool install rigbay

# Launch Rigbay (on Windows you can also run `rigbayw` for a windowless launch)
rigbay

# Optional: add OS app launcher / Start Menu shortcut and login autostart
rigbay --install-desktop --autostart
```

> **Linux Tip (Reuse distro PyQt6 for a tiny ~150 KB install):**  
> `sudo apt install python3-pyqt6 python3-psutil && pipx install --system-site-packages rigbay`

### Option 2: Portable Windows `.zip` or Native Linux `.deb`

Download from [GitHub Releases](https://github.com/sudo-alex/rigbay/releases):
- **Windows (zero Python required):** Download `rigbay-v<version>-windows-x64.zip`, extract, and run `rigbay.exe` *(optional: run `rigbay.exe --install-desktop --autostart` for Start Menu + login startup)*.
- **Ubuntu 24.04 / 26.04 LTS, Kubuntu, Debian:** `sudo apt install ./rigbay_*_all.deb`

### Option 3: From Source

```bash
git clone https://github.com/sudo-alex/rigbay.git
cd rigbay

# Install system Qt6 + psutil once:
#   Ubuntu 24/26 LTS / Kubuntu / Debian: sudo apt install python3-pyqt6 python3-psutil
#   Fedora KDE:                          sudo dnf install python3-pyqt6 python3-psutil
#   Arch / CachyOS / EndeavourOS:        sudo pacman -S python-pyqt6 python-psutil

./bin/rigbay
# Optional local desktop launcher + autostart:
./install.sh --autostart
```

---

## 8 Architectural UI Designs

| # | Design (`--design`) | Signature Architecture |
|---|---|---|
| 01 | **Alien: Romulus** (`romulus`) | Sharp `0px` double-frame CRT bulkhead, radial corner vignette, `MU/TH/UR 6000` hatch header, solid inverted phosphor bars, CRT power-on boot beam, scanlines |
| 02 | **NERV / MAGI** (`nerv`) | Evangelion tactical octagon with 45° chamfered corners, `MELCHIOR·1 / BALTHASAR·2 / CASPER·3` tri-node header, hazard chevrons, slanted `///` meters |
| 03 | **Star Trek LCARS** (`lcars`) | Federation asymmetrical swept-elbow top rail, segmented amber/lilac/periwinkle left spine, capsule end-cap headers, pill meters |
| 04 | **Braun / OP-1 Studio** (`braun`) | Matte architectural drafting deck with micro-dot grid, **3 spring-damped Analog Tachometer Dials** (`RIG PWR`, `VRAM POOL`, `CPU LOAD`), tactile micro-LED meters |
| 05 | **Fallout Pip-Boy** (`fallout`) | Curved `18px` CRT tube bezel with 4 corner bolts, notched `PIP-BOY 3000` header rail, `[|||||||||.....]` vertical-tick gauges |
| 06 | **Nothing Dot-Matrix** (`dotmatrix`) | Minimalist obsidian `16px` monochrome glass, **3×5 LED Dot-Matrix hero numerals**, circular dot meters (`●●●●●○○○○`), pulsing crimson live indicator |
| 07 | **Swiss E-Ink Studio** (`eink`) | Dedicated **daylight light-mode** warm alabaster matte paper (`#f2efe9`), hairline ink rules, drafting crop marks, International Orange (`#ff4d00`) accents |
| 08 | **Cyberdeck Glass** (`cyberdeck`) | Sleek modern unix-ricing frosted glass shell, live animated header heartbeat oscilloscope strip, glowing glass headers, neon gradient bars |

Pair any design with `Design Default (Auto)` or override with **12 palettes**:  
`romulus-crt` · `muthur-amber` · `nostromo-ice` · `vault-pipboy` · `nerv-magi` · `lcars-tng` · `braun-orange` · `nothing-mono` · `swiss-paper` · `cyber-neon` · `tokyo-synth` · `kde-adaptive`

---

## Quick CLI Examples

```bash
rigbay --design lcars                    # Star Trek LCARS Federation
rigbay --design eink                     # Swiss E-Ink Daylight Matte Paper
rigbay --design nerv                     # Evangelion NERV / MAGI Tactical
rigbay --profile "DCC WORKSTATION"       # Braun OP-1 · Nuke/Houdini/Unreal + RAM/Swap/IOPS
rigbay --profile "LLM OPS"               # Romulus CRT · Multi-GPU VRAM + Live Tok/s
rigbay --bar                             # Slim 42px Edge Dock Bar
rigbay --cpu-view heat                   # High-core 2D CPU heatmap (scales to 256+ threads)
rigbay --peaks                           # Show Session Benchmark Peak-Hold strip
rigbay --opaque                          # 100% solid opaque mode (zero compositing needed)
rigbay --bg-image ~/Pictures/art.png     # Custom backdrop with soft readability blur & tint
rigbay --bg-preset hexmesh               # Subtle low-noise procedural backdrop texture
rigbay --llm-endpoint http://127.0.0.1:8000

# Built-in pixel-truth transparency & click-collapse verification tool:
rigbay-verify --live --out /tmp/rigbay-verify
```

---

## Keyboard Shortcuts

| Key | Action |
|---|---|
| `/` or `Ctrl+K` | Open **Fuzzy Command Palette** (`nerv`, `lcars`, `eink`, `bar`, `reclaim`, `opacity 55`, `snap tr`…) |
| `?` | Toggle **Keybindings & Quick-Help Overlay** |
| `D` / `M` | Cycle **8 UI Designs** / **12 Color Palettes** |
| `B` | Toggle **Slim 42px Edge Dock Bar** (`BAR` ↔ `FULL`) |
| `P` | Toggle **Session Benchmark Peak-Hold Strip** (with 1-click Markdown `COPY`) |
| `1` – `5` | Switch **Views** (`ALL`, `LLM`, `DCC`, `GAME`, `MINI`, `AUDIT`, or custom views) |
| `E` | Expand All / Collapse All sections |
| `T` / `L` | Cycle window mode (`Top` / `Float` / `Desktop`) / Lock drag |
| `+` / `-` | Adjust transparency ±5% |
| `A` / `S` | Toggle 30 FPS Animations / CRT Scanlines |

---

## Wayland & KDE Plasma Tips

Rigbay runs natively on **Wayland** (`qt6-wayland`) and **X11** across KDE Plasma 6, Kubuntu / Ubuntu 24.04 & 26.04 LTS, Debian, Fedora KDE, and Arch:

- **Native ARGB Glass on Wayland**: Transparency works out of the box with zero configuration — fullscreen apps and games can never disable KWin compositing on Wayland.
- **Persistent Always-on-Top & Position on KDE Wayland**: Because Wayland does not allow applications to force Always-on-Top or global `(x, y)` coordinates programmatically, add a 1-time KWin Window Rule (**System Settings → Window Management → Window Rules → Add New**):
  - Match `Window class` = `rigbay` (or `Window title` = `Rigbay`)
  - Enable **Keep above other windows** (`Force` → `Yes`) and **Position** (`Remember`)
- **X11 Without Compositor**: If X11 compositing is disabled or blocked by a fullscreen game/Unreal Editor, choose **Transparency → Mode: Off (100% Solid)** (or pass `--opaque`) for a crisp, zero-flicker opaque HUD, or pair it with a custom background image / subtle procedural texture.
- **Safe Config Upgrades**: Rigbay versions `~/.config/rigbay/config.json` (`config_version`), automatically saves safety backups (`config.v1.bak.json`, `config.corrupt-*.bak`) before schema migrations or corrupt-file recovery, and uses PID-isolated atomic writes.

---

## License

MIT © [Alexander Chavez](LICENSE)
