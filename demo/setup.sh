#!/usr/bin/env bash
# one-time setup on the Raspberry Pi: creates a virtual environment and installs the four components
set -euo pipefail
DEMO_DIR="$(cd "$(dirname "$0")" && pwd)"
REPO="$(dirname "$DEMO_DIR")"
VENV="${DEMO_VENV:-$DEMO_DIR/.venv}"

PYTHON="${PYTHON:-}"
if [ -z "$PYTHON" ]; then
    for candidate in python3.14 python3.13 python3.12 python3.11 python3; do
        if command -v "$candidate" >/dev/null 2>&1; then PYTHON="$candidate"; break; fi
    done
fi
[ -n "$PYTHON" ] || { echo "no python3 found: sudo apt install python3 python3-venv"; exit 1; }
echo "python: $($PYTHON --version) ($PYTHON)"

# the code uses datetime.UTC, which needs Python 3.11 or newer
if ! "$PYTHON" -c 'import sys; sys.exit(0 if sys.version_info >= (3, 11) else 1)'; then
    echo "Python 3.11 or newer is needed. With uv installed: uv venv --python 3.14 $VENV  (then run this script again)"
    exit 1
fi

if [ ! -x "$VENV/bin/python" ]; then
    "$PYTHON" -m venv "$VENV" || { echo "venv failed: sudo apt install python3-venv"; exit 1; }
fi

# install in dependency order: the adapter needs the SDK
"$VENV/bin/pip" install -q --upgrade pip
for component in 02-compliance-logging-sdk 01-compliance-adapter 03-compliance-forwarder 04-compliance-backend; do
    echo "installing $component"
    "$VENV/bin/pip" install -q -e "$REPO/$component"
done

# check that everything imports before the curator sees it fail
SIGNING_KEY=check "$VENV/bin/python" -c "
import compliance_logging_sdk.core, compliance_adapter.adapter, compliance_forwarder.forwarder, compliance_backend.main
print('imports ok')"

command -v tmux >/dev/null 2>&1 || echo "tmux is missing: sudo apt install tmux"
echo "setup done. start the demo with: $DEMO_DIR/demo.sh start"
