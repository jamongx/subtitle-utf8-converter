#!/bin/bash
# Wrapper script for the subtitle UTF-8 converter.
#
# Deployment layout:   /volume2/video/scripts/utf8/run.sh
# Configuration:       .env in the same directory (VIDEO_DIR, EXTENSIONS,
#                      BACKUP, REPORT_NAME)
#
# Usage:
#   ./run.sh                     # use VIDEO_DIR from .env
#   ./run.sh /some/other/dir     # explicit target directory
#   ./run.sh --dry-run           # preview without writing
#   ./run.sh --help

set -euo pipefail

# Allow overriding the Python interpreter via the PYTHON env variable;
# otherwise default to the SynoCommunity Python 3.12 install path.
PYTHON="${PYTHON:-/usr/local/bin/python3.12}"
SCRIPT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
PY_SCRIPT="$SCRIPT_DIR/convert_smi_to_utf8.py"

if [[ ! -x "$PYTHON" ]]; then
    echo "Error: $PYTHON not found or not executable." >&2
    echo "Install SynoCommunity Python 3.12, or set PYTHON=/path/to/python3." >&2
    exit 1
fi

if [[ ! -f "$PY_SCRIPT" ]]; then
    echo "Error: $PY_SCRIPT not found" >&2
    exit 1
fi

exec "$PYTHON" "$PY_SCRIPT" "$@"
