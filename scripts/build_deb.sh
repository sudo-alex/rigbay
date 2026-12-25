#!/usr/bin/env bash
# Build a clean native .deb package for Ubuntu 24.04 / 26.04 LTS & Debian using dpkg-deb.
set -euo pipefail

ROOT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"
VERSION="$(RIGBAY_ROOT="${ROOT_DIR}" python3 -c 'import os, sys; sys.path.insert(0, os.environ["RIGBAY_ROOT"]); import rigbay; print(rigbay.__version__)')"
OUT_DIR="${1:-${ROOT_DIR}/dist}"
PKG_NAME="rigbay"
STAGE="$(mktemp -d)"
trap 'rm -rf "${STAGE}"' EXIT

mkdir -p "${OUT_DIR}"
mkdir -p "${STAGE}/DEBIAN"
mkdir -p "${STAGE}/usr/lib/python3/dist-packages"
mkdir -p "${STAGE}/usr/bin"
mkdir -p "${STAGE}/usr/share/applications"
mkdir -p "${STAGE}/usr/share/icons/hicolor/scalable/apps"
mkdir -p "${STAGE}/usr/share/doc/${PKG_NAME}"

cp -a "${ROOT_DIR}/rigbay" "${STAGE}/usr/lib/python3/dist-packages/rigbay"
find "${STAGE}/usr/lib/python3/dist-packages/rigbay" -name "__pycache__" -type d -exec rm -rf {} +

cat > "${STAGE}/usr/bin/rigbay" <<'EOF'
#!/usr/bin/env python3
from rigbay.__main__ import main
raise SystemExit(main())
EOF
chmod 0755 "${STAGE}/usr/bin/rigbay"

cat > "${STAGE}/usr/bin/rigbay-verify" <<'EOF'
#!/usr/bin/env python3
from rigbay.tools.verify import main
raise SystemExit(main())
EOF
chmod 0755 "${STAGE}/usr/bin/rigbay-verify"

cp "${ROOT_DIR}/rigbay/assets/rigbay.svg" "${STAGE}/usr/share/icons/hicolor/scalable/apps/rigbay.svg"
cp "${ROOT_DIR}/LICENSE" "${STAGE}/usr/share/doc/${PKG_NAME}/copyright"

if ! PYTHONPATH="${ROOT_DIR}${PYTHONPATH:+:${PYTHONPATH}}" python3 -m rigbay.desktop --print-desktop /usr/bin/rigbay > "${STAGE}/usr/share/applications/rigbay.desktop" 2>/dev/null; then
    cat > "${STAGE}/usr/share/applications/rigbay.desktop" <<'EOF'
[Desktop Entry]
Type=Application
Name=Rigbay
GenericName=System Telemetry HUD
Comment=Conky-light, multi-design workstation HUD for GPUs, LLMs, VFX/DCCs & CPU cores
Exec=/usr/bin/rigbay
Icon=rigbay
Terminal=false
Categories=System;Monitor;Utility;
Keywords=monitor;gpu;nvidia;amd;conky;hud;temps;iops;llm;dcc;htop;wayland;
StartupNotify=false
StartupWMClass=rigbay
EOF
fi

INSTALLED_KB="$(du -sk "${STAGE}/usr" | awk '{print $1}')"

cat > "${STAGE}/DEBIAN/control" <<EOF
Package: ${PKG_NAME}
Version: ${VERSION}
Section: utils
Priority: optional
Architecture: all
Installed-Size: ${INSTALLED_KB}
Depends: python3 (>= 3.10), python3-pyqt6, python3-psutil
Recommends: qt6-wayland
Maintainer: Alexander Chavez <sudo-alex@users.noreply.github.com>
Homepage: https://github.com/sudo-alex/rigbay
Description: Conky-light multi-design Linux workstation telemetry HUD
 Rigbay is an auto-generated, collapsible desktop telemetry HUD with 8 distinct
 architectural UI designs (Alien Romulus CRT, Fallout Pip-Boy, NERV MAGI,
 Star Trek LCARS, Braun OP-1 Studio, Nothing Dot-Matrix, Swiss E-Ink, and
 Cyberdeck Glass), live local-LLM metrics, VFX/3D DCC pipeline monitoring,
 htop per-core bars & 256-core heatmap, and native Wayland + X11 transparency.
EOF

DEB_PATH="${OUT_DIR}/${PKG_NAME}_${VERSION}_all.deb"
chmod 0755 "${STAGE}" "${STAGE}/DEBIAN"
find "${STAGE}" -type d -exec chmod 0755 {} +
find "${STAGE}" -type f -exec chmod 0644 {} +
chmod 0755 "${STAGE}/usr/bin/rigbay" "${STAGE}/usr/bin/rigbay-verify"
dpkg-deb --build --root-owner-group "${STAGE}" "${DEB_PATH}"
echo "Built ${DEB_PATH}"
