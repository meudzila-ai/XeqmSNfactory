#!/bin/bash

# Change to the directory where this script is located
cd "$(dirname "$0")"

# Set the entry point file
LAUNCH_FILE="ui.py"

echo "=========================================="
echo "   XeQM SN Factory: Diagnostic Launch"
echo "=========================================="

# Check if the entry point file exists
if [ ! -f "$LAUNCH_FILE" ]; then
    echo "[ERROR] File $LAUNCH_FILE not found!"
    echo "Please check if your file is named ui.py"
    read -p "Press Enter to close this window..."
    exit 1
fi

# Check required Python libraries
echo "[INFO] Checking Python environment..."
python3 -c "import requests, yaml" >/dev/null 2>&1
if [ $? -ne 0 ]; then
    echo "[WARNING] Missing libraries! Please install requirements."
fi

echo "[INFO] Launching program: $LAUNCH_FILE"
echo "------------------------------------------"

# Launch the application
python3 "$LAUNCH_FILE"
EXIT_CODE=$?

if [ $EXIT_CODE -ne 0 ]; then
    echo ""
    echo "[ERROR] The program closed with an error (code $EXIT_CODE)"
fi

echo ""
read -p "Press Enter to close this window..."
