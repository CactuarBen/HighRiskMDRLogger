# sourced by every pane of the demo: sets the folders and the address of the backend
# (the signing key is NOT exported here: only the backend and the purge command read it)
DEMO_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
export DEMO_DIR
export DEMO_STATE="${DEMO_STATE:-$DEMO_DIR/state}"
export DEMO_VENV="${DEMO_VENV:-$DEMO_DIR/.venv}"
export DEMO_PORT="${DEMO_PORT:-8000}"
export DEMO_URL="${DEMO_URL:-http://127.0.0.1:$DEMO_PORT}"
mkdir -p "$DEMO_STATE"
if [ ! -f "$DEMO_STATE/signing.key" ]; then
    (umask 077; python3 -c "import secrets; print(secrets.token_hex(32))" > "$DEMO_STATE/signing.key")
fi
export PATH="$DEMO_VENV/bin:$PATH"
