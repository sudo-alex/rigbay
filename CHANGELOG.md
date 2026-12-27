# Changelog

All notable changes to Rigbay are documented here.

## [0.13.2] - 2026-12-26

### macOS Desktop Integration
- **Native `~/Applications/Rigbay.app` Bundle**: `rigbay --install-desktop` on macOS now builds a real `~/Applications/Rigbay.app` bundle (`Contents/Info.plist`, venv-aware executable `Contents/MacOS/Rigbay`, multi-resolution `rigbay.icns` rendered from the bundled SVG via `qlmanage`/`sips`/`iconutil`, and immediate `lsregister` Spotlight/Finder registration) so Rigbay shows up in Spotlight, Applications, and can be pinned to the Dock.
- **Autostart Separation**: `~/Library/LaunchAgents/com.rigbay.hud.plist` is now only written when `--autostart` is passed (and points at `Rigbay.app`'s launcher); `--uninstall-desktop` cleanly removes both `Rigbay.app` and the LaunchAgent plist.
- **macOS Adaptive Accent Guard**: Validated RGB channel integer types in `_read_macos_accent_rgb()` and preserved `QApplication.instance()` in CLI test mocks.

## [0.13.1] - 2026-12-25

### Bug Fixes & Cross-Platform CI Hardening
- **Deeply Nested JSON Config Resilience (Python 3.10)**: Caught `RecursionError` alongside `(OSError, ValueError, UnicodeDecodeError)` in `RigbayConfig._read_raw_json()` so hostile deeply-nested JSON configs recover cleanly on Python 3.10+.
- **Cross-Platform Test Portability & Quality Gate**: Fixed unreferenced `QApplication` lifetime in `test_r4_clickable_banner_bounds_check`, removed Linux-only `/tmp` and `/proc/net/tcp` assumptions from `TestR2Regressions` on Windows/macOS, and installed `flake8` across Windows and macOS CI/release jobs so `scripts/check_quality.py` runs consistently on every platform.

## [0.13.0] - 2026-12-25

### Kernel-Inspired KISS Refactoring & Permanent Quality Gates
- **Permanent Structural & Static Quality Gate (`scripts/check_quality.py` + `CODING_STYLE.md`)**: Enforces Linux-kernel-inspired KISS caps across all `rigbay/` production code (`function length <= 60 lines`, `visual nesting depth <= 3`, `cyclomatic complexity <= 15`, zero bare/broad `except Exception:` blocks, zero workstation hardcodes), alongside `flake8`, `ruff` (including `C90`), `mypy`, `shellcheck`, `unittest`, and `--release` `.deb`/wheel content verification in CI and release workflows.
- **Flat UI Modularization & Dispatch Tables**: Replaced giant per-design `if/elif` paint chains with `dict[str, Callable]` dispatch tables and `UIDesignSpec` metadata (`short_tag`, `brand_glyph`); split `widgets.py`, `modules.py`, and `main_window.py` into focused flat modules (`charts.py`, `hero.py`, `overlays.py`, `sections.py`, `widget_utils.py`, `shell_painter.py`, `menus.py`, `disk_inspector.py`, `package_inspector.py`, `async_workers.py`, `palette_commands.py`, `window_transparency.py`, `window_telemetry.py`, `window_profiles.py`) with backwards-compatible re-exports.
- **Collector & Platform Consolidation**: Broke the `storage.py <-> dcc.py` circular import via `rigbay/collectors/fs_safety.py`, unified executable-basename process classification in `rigbay/collectors/proc_classify.py`, unified all alert threshold tables onto `RigbayConfig.warn_*`, centralized XDG/OS helpers in `platform_os.py`, unified `.desktop` generation with FreeDesktop two-pass `Exec=` escaping, and removed all workstation-specific hardcodes.

### Correctness, Leaks & Safety Fixes
- **Memory & Signal Fixes**: Fixed persistent tray `QMenu` submenu/action leak on every rebuild (`deleteLater()` before `clear()`), fixed KDE Plasma single-click double-execution in `CommandPaletteOverlay`, removed ~100 lines of unreachable broken paint code in `PhosphorBar`/`SegmentedMemBar`, and added click-drag-out bounds checks (`_ClickableBanner` and clickable rows).
- **Fail-Closed Safety & Honest Diagnostics**: Hardened `_ProcRow._confirm_kill` to fail closed using `proc.create_time()`, guarded `LlmCollector` Prometheus parsing against `+Inf`/`-Inf`, stopped `rigbay-verify --live` from faking pass on capture failure, and installed non-fatal `XSetErrorHandler` + format-32 checks + negative-origin clipping in `x11_effects.py`.
- **Config v3, CLI & Auto-Profile Semantics**: Bumped `CONFIG_SCHEMA_VERSION = 3` (migrating `(-1, -1)` only for `v <= 2` while preserving literal `(-1, -1)` in v3, fixing `opacity_mode: null`, adding `os.fsync()`, `0600` backup permissions, and stopping spurious repair backups); made CLI overrides session-only with strict `--profile`/`--snapshot` handling; paused Auto-Profile for the session on manual UI tweaks; decoupled visual restyling from telemetry push; and eliminated redundant `MINIMAL BAR` cascades and dock-mode hide/show thrashing.
- **Cross-Platform & Collector Fixes**: Fixed Windows `"Local Area Connection"` NIC dropping, Scoop NTFS junction detection, LHM timeout backoff/`°F`/NVMe matching, WinReg active GPU checks, Ghost Mode & blur sync on `EdgeDockBar`, 64-core DCC/GAME thresholds, Debian `~bpo` kernel comparisons, real IPv6 `socket.inet_ntop` decoding, multi-path reclaim commands, multi-battery aggregation, NVML partial-init shutdown, and symlinked-root `safe_rm_command` validation.

### Performance
- **40% Lower Tick CPU & 3.7× Faster `HtopCoreMatrix` Painting**: Batched `QPainter.drawLines`/`drawPoints`/`drawRects` and hoisted `QPen`/`QFont` allocations in `charts.py`, bounded `scaling_cur_freq` sysfs sampling to ≤ 16 evenly spaced cores, gated 30 FPS idle repaints to animated designs/widgets only, removed the dead per-tick `SystemCollector` workload loop, moved `psutil.disk_usage()` mount polling off the GUI thread, added `/v1/models` failure backoff, eliminated double PyQt6 startup in `bin/rigbay`, and replaced the pure-Python pixel loop in `rigbay-verify` with `constBits()`/`memoryview`.

## [0.12.0] - 2026-12-17

### Security
- **Origin-Scoped LLM API Keys (`S1`)**: `LlmCollector` now sends `Authorization: Bearer` only when scheme, host, and port exactly match the user's explicitly configured endpoint; dropped generic `LLM_API_KEY` env fallback (keeping `RIGBAY_LLM_API_KEY`), synchronized endpoint/key access under lock, and updated the UI prompt to bind an explicit endpoint alongside the key.
- **Allow-Listed Cleanup Commands & Safe Cache Globbing (`S2`)**: Switched `safe_rm_command()` from a deny-list to an allow-list of known cache/temp roots and shared `safe_glob_dirs()` across DCC and storage reclaim scanners to skip symlinks/junctions, foreign-owned `/tmp` entries, and root escapes.
- **Private Atomic Config Writes & Masked Key Prompt (`S3`)**: Created config temp files directly at `0600` (`O_EXCL`) with randomized names (never widening to `0644`), set newly created config directories to `0700`, and switched the LLM API key prompt to password echo mode without pre-filling the stored key.
- **Per-User IPC Socket Path (`S4`)**: Moved POSIX single-instance `QLocalServer` sockets out of shared `/tmp` into a validated private `0700` `$XDG_RUNTIME_DIR/rigbay/ipc.sock` (falling back to `0700` `config_dir()` or a short `0700` user dir within the 104-byte Unix `sun_path` limit).
- **Least-Privilege Workflows & SHA Pinning (`S5`)**: Set top-level `permissions: contents: read` on `ci.yml` and `publish.yml` (scoping write permissions strictly to the publishing jobs) and pinned all GitHub Actions to full 40-character commit SHAs.
- **HTTPS Endpoint Preservation & `install.sh` XDG Quoting (`S6`)**: Preserved explicit `https://` schemes in `LlmMetrics.endpoint` so Web UI links never downgrade to `http://`, and updated `install.sh` to honour `XDG_DATA_HOME`/`XDG_CONFIG_HOME` and quote `Exec=` paths per the Desktop Entry spec.

### Correctness
- **Instant Section Toggle Without Animations (`C1`)**: `TerminalSection.toggle()` and `set_expanded()` now apply changes immediately when the window animation timer is stopped (`--no-animations`), preventing stuck zero-height bodies.
- **No Zombie Process Without System Tray (`C2`)**: Closing the window when no tray icon is visible now routes cleanly through `quit_app()`, shutting down workers and exiting `app.exec()` instead of leaving a dead process holding the IPC socket.
- **Ephemeral Auto-Profiles & Complete Baseline Restore (`C3`)**: Automatic workload profiles now apply without saving temporary settings to disk, restore window flags/opacity/mode buttons cleanly on IDLE, and restore the user's baseline before saving if Rigbay quits mid-workload.
- **Truncated Disk Scan Lower-Bound Markers (`C4`)**: `_dir_size_fast()` now returns `(size_bytes, truncated)` and marks capped directory/reclaim/DCC totals with `≥` in Disk Space Breakdown so partial scans are never presented as exact.
- **Hidden-Window Menu Actions (`C5`)**: Replaced `sec.isVisible()` checks with `not sec.isHidden()` across `save_custom_view`, `toggle_expand_all`, `set_all_expanded`, `_jump_to_mount`, `_jump_to_module`, and the Modules submenu so dock-bar and tray-hidden actions never see an empty layout.
- **Cancellable Package & Disk Workers (`C6`)**: Added cooperative `threading.Event` cancellation and `Popen` termination to `PackageCollector`, and detached long-running `QThread`s on shutdown so quitting mid-scan never aborts Qt.
- **Hostile Config Resilience (`C7`)**: Handled `OverflowError` and non-finite floats (`1e999`, `NaN`, `inf`) in `_safe_int`/`_safe_float`, deep-validated every custom profile field in `clamp()`, and automatically backed up configs that required field-level repair.
- **Additional Correctness Fixes (`C8`)**: Supported negative multi-monitor `x`/`y` coordinates (`None` unset sentinel), keyed `CautionBanner` dismissals on stable alert IDs, anchored GPU/DCC/LLM process regexes and excluded idle Steam clients, required all expected transparency modes to pass in `rigbay-verify`, fixed thousands-comma size parsing (`1,234.5 MB`), excluded newer unbooted kernels from old-kernel cleanup, and normalized `--bg-image` paths to absolute.

### Performance
- **Background Process Scanning & Lazy `cmdline` (`P1`)**: Moved `ProcessDccCollector` scanning onto a background sampler thread matching `LlmCollector` and deferred `proc.cmdline()` reads until after RAM/CPU/VRAM filtering so process enumeration never stalls the GUI thread.
- **Non-Blocking Fallbacks (`P2`)**: Moved `nvidia-smi` fallback, macOS `ioreg`, and Windows LibreHardwareMonitor HTTP probes onto daemon background threads with exponential backoff (and disabled `nvidia-smi` fallback immediately when the binary is absent).
- **Hidden-State Throttling (`P3`)**: Centralized visibility handling across both `RigbayWindow` and `EdgeDockBar` to stop 30 FPS animations, slow telemetry and background collectors to 6s while hidden, and skip hidden widget repaints while keeping tray tooltips and auto-profiles alive.
- **Smooth Opacity Slider (`P4`)**: Cached applied X11/DWM opacity & blur state to avoid redundant native window calls per drag step, debounced config writes (`350 ms` timer flushed on exit), and stopped rebuilding the tray menu on every slider tick.

### Windows Usability
- **LibreHardwareMonitor Setup Guide & Direct Link**: Added a Windows-only `Setup Windows Temps & Fans (LibreHardwareMonitor)…` menu & Command Palette action (plus `?` Help overlay tip and 3-step `README.md` guide) linking directly to LibreHardwareMonitor Releases for 1-click setup of CPU, motherboard, NVMe temperatures, and fan RPMs.

## [0.11.0] - 2026-12-16

### Cross-Platform Support (Linux Primary · Windows Tier-1 · macOS Tier-2)
- **Zero Linux Regressions**: Every Linux zero-subprocess path (`/proc/*`, `/sys/class/hwmon`, `amdgpu` sysfs, `libnvidia-ml.so.1`, `libX11`, APT/Snap/Flatpak/RPM/Pacman, `~/.config/rigbay`) remains intact behind OS dispatch guards.
- **Tier-1 Windows Support (Zero Admin, Zero New Dependencies)**:
  - **NVIDIA Telemetry via `nvml.dll`**: Direct `ctypes.WinDLL` NVML loading for full multi-GPU utilization, VRAM, temperature, power, fan, clocks, P-state, and per-process VRAM tagging.
  - **AMD / Intel GPU Registry Fallback & Optional LibreHardwareMonitor Bridge**: Reads Windows display adapters via `winreg` when NVML is absent, and auto-detects optional LibreHardwareMonitor web server (`http://127.0.0.1:8085/data.json`, 30s idle backoff) for CPU, motherboard, NVMe temperatures & fan RPMs (cleanly hides `Thermals & Fans` when no sensors are present).
  - **Native Windows Desktop Polish**: OS-native `%APPDATA%\rigbay\config.json`, Windows 11 DWM Acrylic blur toggle, Win32 click-through Ghost Mode (`WS_EX_TRANSPARENT`), Windows DWM Adaptive accent palette, `Cascadia Mono` / `Consolas` font priority, `rigbayw` windowless GUI script, Start Menu `.lnk` + `HKCU\...\Run` autostart via `rigbay --install-desktop --autostart`, Windows `.exe` VFX/DCC & LLM process classification, `winreg` + Scoop installed apps inventory, Windows `RECLAIM` cache advisor, and portable `rigbay-v<ver>-windows-x64.zip` GitHub Releases.
- **Tier-2 macOS Support**:
  - Zero-sudo Apple Silicon / Metal GPU telemetry (`ioreg -c IOAccelerator`), native Quartz ARGB glass & adaptive accent, `SF Mono` / `Menlo` font priority, `~/Library/Application Support/rigbay/config.json`, Homebrew + `/Applications` `.app` inventory, macOS `RECLAIM` caches, and `~/Library/LaunchAgents/com.rigbay.hud.plist` via `--install-desktop --autostart`.
- **Cross-Platform Collector & UI Fixes**:
  - Guarded POSIX-only calls (`os.getuid()`, `os.uname()`, `os.getloadavg()`, `st_blocks`, `os.kill(SIGTERM)`), unified cross-platform URL/folder opening in `platform_os.py`, added `psutil.sensors_battery()` laptop battery support, and expanded GitHub Actions CI to test **Linux (`ubuntu-24.04`), Windows (`windows-latest`), and macOS (`macos-latest`)**.

### Deep Measurement Efficiency, Security & Code Quality Pass
- **14× Faster Full Telemetry Tick (`12.4 ms` → `< 0.9 ms` per 1s tick on dual-GPU workstation)**:
  - **Zero Redundant Per-Tick QSS Reparsing (`66` → `0` `setStyleSheet()` calls/tick)**: Added `set_style_cached()` across all live telemetry labels/headers/pills, guarded `CollapsibleSectionHeader.set_summary()` against unchanged alert colors, and skipped hidden `EdgeDockBar` telemetry work when dock mode is inactive (`4.24 ms` → `0.065 ms` UI apply time, **65× faster**).
  - **13.7× Faster GPU Sampling (`5.81 ms` → `0.42 ms`)**: Cached NVML function pointers, polled slow-changing NVML fan speed (3s) & power limits (10s), cached `/proc/<pid>` GPU process classification (5s TTL), and cached Linux AMD DRM sysfs enumeration (60s).
  - **23× Faster Thermal Sensor Polling (`1.31 ms` → `0.056 ms`)**: Moved PCIe NVMe Admin `temp1_input` reads onto the 2.5s cadence alongside SMBus board/fan sensors while keeping fast CPU MSR sensors (`k10temp`/`coretemp`) at 1s, plus direct `open()` reads without `Path` allocations and 4s NIC link-speed caching.
- **Security Hardening & Quality**:
  - **Redirect SSRF / Token Exfiltration Guard**: Blocked HTTP 3xx redirects (`_NoRedirectHandler` / `_LhmNoRedirect`) and system proxies in local LLM and LibreHardwareMonitor probes.
  - **Config & Input Hardening**: Enforced `2 MiB` config load cap, `32 MiB` background image cap, `http`/`https` scheme validation on `llm_endpoint`, control-character rejection on `background_image` and `safe_rm_command()`, `custom_views`/`profiles` size caps, PowerShell env-var argument passing (no string interpolation) + `CREATE_NO_WINDOW` in Windows shortcuts, IPC socket read-drain, adaptive low-RAM caution threshold for 8–16 GiB laptops, and zero unused imports across the entire codebase.

## [0.10.0] - 2026-12-15

### Trimmed Complexity & Clean 3-Mode Transparency
- **Removed Pseudo-Glass Mode**: Dropped X11 root-grabbing/hide-sleep Pseudo-Glass (`pseudo` mode) and dead `_XROOTPMAP_ID` grab code for a faster, simpler, flicker-free experience.
- **Clean 3-Mode Transparency (`Off` / `Glass` / `Window`) + True 100% Solid**: Added `--opaque` / `--solid` CLI flag and `Mode: Off (100% Solid)`, fixed the bug where `100%` opacity previously capped shell alpha at `0.68` (and Edge Dock Bar at `0.95`), and ensured switching composite profiles keeps `Off` mode solid.
- **Crisp HiDPI (`1.5×` / `2×`) Shell Cache**: Cached shell `QPixmap` now renders at full physical `devicePixelRatioF()` resolution instead of `1×` logical pixels.

### Reliability & UI Bug Fixes
- **Fixed Ghost Mode (X11 Click-Through)**: Preserves `(x, y)` window position, keeps telemetry & animation timers running, displays `GHOST · TRAY TO EXIT` in the footer, refuses to engage without a visible tray icon, and automatically exits Ghost Mode if the tray icon is disabled.
- **Fixed `Alt+F4` / `closeEvent` Zombie Freeze**: Closing the window when the system tray is visible now hides cleanly without stopping telemetry timers or shutting down collectors.
- **Fixed KDE Plasma Tray `QMenu` Churn**: Reuses a single persistent `QMenu` (repopulated in-place via `aboutToShow` and state changes) for stable `QDBusMenuExporter` behavior, and keeps `Show Rigbay` / `Hide Rigbay` synchronized.
- **Fixed Edge Dock Bar `QMenu` Leak, CRT Boot Overlay Failsafe, & Auto-Profile Guard**: Added `deleteLater()` for dock bar popup menus, a 600 ms hard failsafe timeout on the CRT boot overlay, and graceful handling if a configured auto-profile name was deleted.

### Config Schema Versioning & Auto-Backups (`config_version = 2`)
- **Automatic Migration & Downgrade Backups**: Automatically writes `config.v<old>.bak.json` before upgrading legacy v1 configs (`pseudo`/`auto`/`both` → `glass`, `solid`/`none` → `off`, legacy `theme` → `design`) or loading future schema versions.
- **Corrupt JSON Preservation & Per-Field Sanitization**: Unparseable or non-object configs are preserved as `config.corrupt-<timestamp>.bak`; malformed field types are sanitized individually without wiping custom views or profiles; atomic saves now use PID-isolated temporary files (`config.json.<pid>.tmp`).

### Security Hardening
- **Single-Instance IPC Access Control**: Restricts `QLocalServer` to the owning user via `SocketOption.UserAccessOption`.
- **SSRF & URL Scheme Guards**: `LlmCollector._http_get()` enforces `http`/`https` schemes and restricts `Authorization: Bearer` headers to loopback or the configured endpoint host; `_open_url()` rejects non-`http`/`https` URLs; `_open_fm()` resolves `os.path.realpath()` before launching `xdg-open`.
- **Safe Process Termination**: Refuses `SIGTERM` on `PID <= 1` or Rigbay's own PID, and verifies live process identity right before `os.kill()` to guard against PID reuse races.
- **Desktop Entry Quoting & Exact IPv6 Loopback**: Quotes spaces/special characters in `rigbay.desktop` `Exec=` arguments and matches exact `::1` in `/proc/net/tcp6`.

## [0.9.0] - 2026-12-15

### Major Performance Overhaul (~5×–10× Lower Idle CPU)
- **Cached Static Shell Renderer**: Replaced 30 FPS Python scanline (`drawLine`) and micro-dot (`drawRect`/`drawEllipse`) loops with tiled `QBrush` textures baked into a single cached ARGB `QPixmap` — slashing animation `paintEvent` time by ~10×–40×.
- **Cached `/sys/class/hwmon` & `cpufreq` Discovery**: Discovers hwmon paths and static labels once per minute and polls slow SMBus board/fan sensors every 2.5s while keeping fast CPU/NVMe every 1s — cutting `tick()` CPU by ~5×.
- **Smart Idle Scope Throttling**: `PhosphorScope` and hero pulse badges render at 30 FPS during active transitions/hover and throttle idle glow to ~4–6 FPS.

### Terminator-Style Background Images & Smart Transparency Advisor
- **Custom Background Image & Subtle Procedural Backdrops**: Add any PNG/JPG/WebP artwork (via **Transparency & Background → Background Image & Texture** or `--bg-image`) with **Fit Modes** (`Fill`, `Fit`, `Stretch`, `Tile`), **Readability Tint / Darkness** (`55%–92%`, default `78%`), **Soft Readability Blur** (on by default so artwork stays atmospheric and never visually noisy), plus 4 ultra-subtle built-in procedural textures (`Blueprint`, `Hex Mesh`, `Starfield`, `Topo Contours`).
- **Smart Transparency Advisor**: Displays live compositor status at the top of the **Transparency & Background** menu, dynamically tags the best mode (`★ Recommended`), and shows a clear `NO COMPOSITOR` footer alert if a composited-only mode is forced while X11 compositing is off.

### Safety, Security & Cross-Hardware Polish
- **Single-Instance Guard**: Re-launching `rigbay` raises the running HUD/dock bar instead of opening duplicate windows (`--new-instance` opt-out).
- **Safe Quoted Cleanup Commands**: `RECLAIM` and DCC cache cleanup commands now shell-quote paths via `shlex.quote()` and refuse unsafe root/home/system targets, plus added **Fedora (`DNF`)** and **Arch (`Pacman`)** reclaimable cache buckets.
- **API Key Hygiene**: `config.json` automatically sets `0600` permissions when `llm_api_key` is saved, and `RIGBAY_LLM_API_KEY` env var is supported.
- **0-GPU Laptop Hero Polish, Dynamic LLM Web UI & Leak Fixes**: Hero panels automatically display `RAM USED` / `RAM FREE` on 0-GPU laptops; LLM right-click menu adapts to `llama-swap`, `vLLM`, `Ollama`, or `llama.cpp`; fixed right-click `QMenu` leaks with `deleteLater()`.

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
