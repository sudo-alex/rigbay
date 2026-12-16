# Changelog

All notable changes to Rigbay are documented here.

## [0.8.1] - 2026-12-15

### System Tray Upgrades & Fixes
- Added **Show System Tray Icon** checkable toggle in the right-click **Display & Speed** menu and Fuzzy Command Palette (`/`), plus `--tray` CLI flag (counterpart to `--no-tray`).
- Added live telemetry hover tooltip on the system tray icon (`GPU °C / % · CPU °C / % · RAM · tok/s` + caution alerts).
- Added **Middle-Click** on the tray icon to toggle the slim 42px **Edge Dock Bar** (`BAR` ↔ `FULL`).
- Added automatic 2-second retry (up to 20s) when autostarting before KDE/GNOME's system tray (`StatusNotifierWatcher`) finishes initializing on login.
- Cleaned up replaced tray `QMenu` instances via `deleteLater()` in `_rebuild_tray_menu()`.

## [0.8.0] - 2026-12-15

Initial public open-source release of **Rigbay** (MIT License).

### Highlights
- **8 Architectural UI Designs**: Alien: Romulus CRT (`romulus`), Fallout Pip-Boy (`fallout`), NERV / MAGI (`nerv`), Star Trek LCARS (`lcars`), Braun / OP-1 Studio (`braun`), Nothing Dot-Matrix (`dotmatrix`), Swiss E-Ink Studio light mode (`eink`), and Cyberdeck Glass (`cyberdeck`) — paired with **12 independent color palettes**.
- **Hardware Auto-Discovery & Zero-Subprocess Telemetry**:
  - Multi-GPU NVML for NVIDIA + pure sysfs `amdgpu` telemetry for AMD Radeon GPUs (auto-hides small iGPUs when discrete GPUs exist).
  - Single-read `/proc/stat` `htop` per-core `USR / SYS / IOWait` stacked bars + high-density `HEAT` 2D matrix scaling cleanly from 4 to 256+ threads with CCD/NUMA group spacing.
  - Thermals & Fans (`hwmon`), RAM/Swap/SHM, Disk IOPS + NVMe temps + hotspot disk explorer + read-only `RECLAIM` space advisor, Network throughput & listening ports, and Installed Packages (`APT`, `Snap`, `Flatpak`, `RPM`, `Pacman`, `pip`, `Cargo`, `npm`).
- **Local LLM Cockpit & VFX/3D DCC Workstation Mode**:
  - Auto-discovers `vLLM`, `llama-swap`, `llama.cpp`, and `Ollama` on localhost with live model name, dual-trace prefill/decode `tok/s`, peak `tok/s`, and KV-cache %.
  - Monitors **Nuke**, **Houdini / Karma XPU / Husk / Hython / Mantra**, **Unreal Editor & ShaderCompileWorker**, **Blender**, **Maya / Arnold**, **DaVinci Resolve**, **Substance 3D**, **Mari**, and **Katana**, plus Nuke/Houdini/Unreal DDC scratch caches and OOM-guard caution banner.
- **Wayland + X11 & Cross-Distro Ready**:
  - Native Wayland ARGB glass and compositor drag (`startSystemMove`) without touching `libX11` under XWayland; automatic X11 Pseudo-Glass fallback when fullscreen apps suspend KWin compositing.
  - Tested on KDE Plasma (Wayland & X11), Ubuntu 24.04 / 26.04 LTS, Debian, Fedora KDE, and Arch.
  - Built-in `rigbay --install-desktop [--autostart]` integration for `pipx` / `uv tool` installs, plus `rigbay-verify` pixel-truth verification CLI.
