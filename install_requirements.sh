#!/usr/bin/env bash
set -e

SCRIPT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
cd "$SCRIPT_DIR"

VENV_DIR="$SCRIPT_DIR/venv"
PACKAGES=("requests" "pyyaml" "psutil" "pyinstaller")

echo "=========================================="
echo "   XeQM SN Factory: Automated Setup"
echo "=========================================="

if ! command -v python3 >/dev/null 2>&1; then
    echo "[ERROR] python3 not found. Please install Python 3."
    exit 1
fi
echo "[OK] Python found: $(python3 --version)"

# 1. Create virtual environment (venv)
if ! python3 -m venv "$VENV_DIR" >/dev/null 2>&1; then
    echo "[INFO] venv module missing. Attempting to install python3-full and python3-venv..."
    if command -v sudo >/dev/null 2>&1 && command -v apt-get >/dev/null 2>&1; then
        sudo apt-get update -qq && sudo apt-get install -y -qq python3-full python3-venv
        python3 -m venv "$VENV_DIR"
    else
        echo "[WARN] Failed to create venv automatically. Installing packages directly..."
        python3 -m pip install --break-system-packages "${PACKAGES[@]}"
        echo "[SUCCESS] Packages installed into the system environment."
        exit 0
    fi
fi

# 2. Install libraries into venv
echo "[INFO] Installing packages into virtual environment ($VENV_DIR): ${PACKAGES[*]}..."
"$VENV_DIR/bin/pip" install --upgrade pip >/dev/null 2>&1 || true
"$VENV_DIR/bin/pip" install "${PACKAGES[@]}"

echo "=========================================="
echo "[SUCCESS] All dependencies installed in: $VENV_DIR"
echo "To activate the environment, run:"
echo "  source venv/bin/activate"
echo "Then build the binary with:"
echo "  pyinstaller --noconfirm --onefile --windowed --icon=xeqm.ico --add-data \"xeqm.ico:.\" ui.py"
echo "=========================================="
