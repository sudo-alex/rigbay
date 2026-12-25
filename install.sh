#!/usr/bin/env bash
set -euo pipefail

# Rigbay user installer (no root required — supports Ubuntu 24/26, Debian, Fedora, Arch, KDE X11 & Wayland).
# Usage:
#   ./install.sh --plan        # preview changes without modifying anything
#   ./install.sh               # install ~/.local/bin/rigbay + SVG icon + desktop launcher
#   ./install.sh --autostart   # also enable login autostart (~/.config/autostart)
#   ./install.sh --uninstall   # remove symlinks, icon, and desktop entries

SCRIPT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
LAUNCHER_SRC="${SCRIPT_DIR}/bin/rigbay"
ICON_SRC="${SCRIPT_DIR}/rigbay/assets/rigbay.svg"

if [[ -n "${XDG_DATA_HOME:-}" && "${XDG_DATA_HOME}" == /* ]]; then
    XDG_DATA_HOME_EFF="${XDG_DATA_HOME}"
else
    XDG_DATA_HOME_EFF="${HOME}/.local/share"
fi

if [[ -n "${XDG_CONFIG_HOME:-}" && "${XDG_CONFIG_HOME}" == /* ]]; then
    XDG_CONFIG_HOME_EFF="${XDG_CONFIG_HOME}"
else
    XDG_CONFIG_HOME_EFF="${HOME}/.config"
fi

BIN_DIR="${HOME}/.local/bin"
APP_DIR="${XDG_DATA_HOME_EFF}/applications"
ICON_DIR="${XDG_DATA_HOME_EFF}/icons/hicolor/scalable/apps"
AUTOSTART_DIR="${XDG_CONFIG_HOME_EFF}/autostart"

BIN_DST="${BIN_DIR}/rigbay"
ICON_DST="${ICON_DIR}/rigbay.svg"
DESKTOP_DST="${APP_DIR}/rigbay.desktop"
AUTOSTART_DST="${AUTOSTART_DIR}/rigbay.desktop"

PLAN=0
AUTOSTART=0
UNINSTALL=0

for arg in "$@"; do
    case "$arg" in
        --plan) PLAN=1 ;;
        --autostart) AUTOSTART=1 ;;
        --uninstall) UNINSTALL=1 ;;
        -h|--help)
            sed -n '3,10p' "$0" | sed 's/^# \{0,1\}//'
            exit 0
            ;;
        *)
            echo "Unknown option: $arg" >&2
            exit 1
            ;;
    esac
done

check_deps() {
    local ok=1
    for mod in PyQt6 psutil; do
        if ! python3 -c "import ${mod}" 2>/dev/null; then
            echo "Missing Python dependency: ${mod}" >&2
            ok=0
        fi
    done
    if [[ "$ok" -eq 0 ]]; then
        if command -v apt >/dev/null 2>&1; then
            echo "Install (Ubuntu 24/26 / Debian): sudo apt install python3-pyqt6 python3-psutil" >&2
        elif command -v dnf >/dev/null 2>&1; then
            echo "Install (Fedora KDE):            sudo dnf install python3-pyqt6 python3-psutil" >&2
        elif command -v pacman >/dev/null 2>&1; then
            echo "Install (Arch / CachyOS):        sudo pacman -S python-pyqt6 python-psutil" >&2
        else
            echo "Install via pip:                 pip install PyQt6 psutil" >&2
        fi
        exit 1
    fi
}

quote_desktop_arg() {
    local arg="$1"
    if [[ "$arg" =~ [[:space:]\"\'\\\$\`\&\|\;\(\)\<\>\~\*\?\#] ]]; then
        arg="${arg//\\/\\\\}"
        arg="${arg//\"/\\\"}"
        arg="${arg//\$/\\\$}"
        arg="${arg//\`/\\\`}"
        arg="\"${arg}\""
    fi
    printf '%s' "${arg//%/%%}"
}

desktop_content() {
    if command -v python3 >/dev/null 2>&1; then
        local generated=""
        if generated="$(PYTHONPATH="${SCRIPT_DIR}${PYTHONPATH:+:${PYTHONPATH}}" python3 -m rigbay.desktop --print-desktop "${BIN_DST}" 2>/dev/null)" && [[ -n "${generated}" ]]; then
            printf '%s\n' "${generated}"
            return 0
        fi
    fi
    local exec_quoted
    exec_quoted="$(quote_desktop_arg "${BIN_DST}")"
    cat <<EOF
[Desktop Entry]
Type=Application
Name=Rigbay
GenericName=System Telemetry HUD
Comment=Conky-light, multi-design workstation HUD for GPUs, LLMs, VFX/DCCs & CPU cores
Exec=${exec_quoted}
Icon=rigbay
Terminal=false
Categories=System;Monitor;Utility;
Keywords=monitor;gpu;nvidia;amd;conky;hud;temps;iops;llm;dcc;htop;wayland;
StartupNotify=false
StartupWMClass=rigbay
EOF
}

refresh_desktop_db() {
    if command -v update-desktop-database >/dev/null 2>&1 && [[ -d "${APP_DIR}" ]]; then
        update-desktop-database "${APP_DIR}" >/dev/null 2>&1 || true
    fi
}

if [[ "$UNINSTALL" -eq 1 ]]; then
    for f in "$BIN_DST" "$ICON_DST" "$DESKTOP_DST" "$AUTOSTART_DST"; do
        if [[ -e "$f" || -L "$f" ]]; then
            if [[ "$PLAN" -eq 1 ]]; then
                echo "[plan] rm -f $f"
            else
                rm -f "$f"
                echo "Removed: $f"
            fi
        fi
    done
    if [[ "$PLAN" -eq 1 ]]; then
        if command -v update-desktop-database >/dev/null 2>&1 && [[ -d "${APP_DIR}" ]]; then
            echo "[plan] update-desktop-database ${APP_DIR}"
        fi
    else
        refresh_desktop_db
    fi
    exit 0
fi

check_deps

if [[ "$PLAN" -eq 1 ]]; then
    echo "[plan] chmod +x ${LAUNCHER_SRC}"
    echo "[plan] ln -sfn ${LAUNCHER_SRC} ${BIN_DST}"
    echo "[plan] install icon -> ${ICON_DST}"
    echo "[plan] write ${DESKTOP_DST}"
    if [[ "$AUTOSTART" -eq 1 ]]; then
        echo "[plan] write ${AUTOSTART_DST}"
    fi
    exit 0
fi

chmod +x "${LAUNCHER_SRC}"
mkdir -p "${BIN_DIR}" "${APP_DIR}" "${ICON_DIR}"
ln -sfn "${LAUNCHER_SRC}" "${BIN_DST}"
if [[ -f "${ICON_SRC}" ]]; then
    cp -f "${ICON_SRC}" "${ICON_DST}"
fi
desktop_content > "${DESKTOP_DST}"
echo "Installed CLI:      ${BIN_DST}"
echo "Installed icon:     ${ICON_DST}"
echo "Installed launcher: ${DESKTOP_DST}"

if [[ "$AUTOSTART" -eq 1 ]]; then
    mkdir -p "${AUTOSTART_DIR}"
    desktop_content > "${AUTOSTART_DST}"
    echo "Enabled autostart:  ${AUTOSTART_DST}"
fi

refresh_desktop_db

if [[ ":${PATH}:" != *":${BIN_DIR}:"* ]]; then
    echo "Note: add ${BIN_DIR} to your PATH to run 'rigbay' from any shell."
fi
echo "Done. Launch with: rigbay"
