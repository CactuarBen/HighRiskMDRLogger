#!/usr/bin/env bash
# launcher of the demo: one tmux window with the backend, the forwarder, the live queue and an operator shell
#   ./demo.sh setup | start | attach [--read-only] | stop | reset | status | outage-stop | outage-start
set -euo pipefail
DEMO_DIR="$(cd "$(dirname "$0")" && pwd)"
# shellcheck source=env.sh
source "$DEMO_DIR/env.sh"
SESSION="${DEMO_SESSION:-compliance-demo}"
PANES="$DEMO_STATE/.panes"

BACKEND_CMD='SIGNING_KEY=$(cat signing.key) uvicorn compliance_backend.main:app --host 127.0.0.1 --port $DEMO_PORT'
FORWARDER_CMD='python -m compliance_forwarder.main --queue-dir queue --backend-url "$DEMO_URL" --state-dir forwarder_state'
WATCH_CMD='python "$DEMO_DIR/watch_queue.py" queue'

# a pane gets the environment of the tmux SERVER, not of this shell, when a tmux server is already running: so the
# settings are passed in the command itself
pane_run() {   # pane_run <pane id> <command>: type the command into the pane
    tmux send-keys -t "$1" "export DEMO_STATE='$DEMO_STATE' DEMO_VENV='$DEMO_VENV' DEMO_PORT='$DEMO_PORT' DEMO_URL='$DEMO_URL'; source '$DEMO_DIR/env.sh'; $2" C-m
}

need() {
    command -v "$1" >/dev/null 2>&1 || { echo "$1 is missing: sudo apt install $1"; exit 1; }
}

cmd_start() {
    need tmux
    [ -x "$DEMO_VENV/bin/python" ] || { echo "run ./demo.sh setup first"; exit 1; }
    if tmux has-session -t "$SESSION" 2>/dev/null; then
        echo "the demo is already running: ./demo.sh attach"
        return
    fi
    mkdir -p "$DEMO_STATE/queue"

    tmux new-session -d -s "$SESSION" -n demo -c "$DEMO_STATE" -x 220 -y 55
    tmux set-option -t "$SESSION" pane-border-status top
    tmux set-option -t "$SESSION" pane-border-format ' #{pane_title} '
    # the mouse is off by default: with it on, a stray scroll or click puts a pane into scroll mode and typing stops
    # (press q to leave it). DEMO_MOUSE=on turns it on
    tmux set-option -t "$SESSION" mouse "${DEMO_MOUSE:-off}"
    tmux set-option -t "$SESSION" status-left-length 120
    tmux set-option -t "$SESSION" status-left ' Ctrl-b o: next pane | q: leave scroll mode | Ctrl-b d: detach (the demo keeps running) '
    tmux set-option -t "$SESSION" status-right ''

    # left column: backend, forwarder, live queue. right: the operator shell
    local p_backend p_forwarder p_queue p_operator
    p_backend=$(tmux display-message -p -t "$SESSION:0" '#{pane_id}')
    p_operator=$(tmux split-window -h -l 55% -P -F '#{pane_id}' -t "$p_backend" -c "$DEMO_STATE")
    p_forwarder=$(tmux split-window -v -l 75% -P -F '#{pane_id}' -t "$p_backend" -c "$DEMO_STATE")
    p_queue=$(tmux split-window -v -l 55% -P -F '#{pane_id}' -t "$p_forwarder" -c "$DEMO_STATE")

    tmux select-pane -t "$p_backend" -T "BACKEND: signs, stores, answers the auditor (127.0.0.1:$DEMO_PORT)"
    tmux select-pane -t "$p_forwarder" -T "FORWARDER: delivers the queue to the backend"
    tmux select-pane -t "$p_queue" -T "CAPTURE: events as the SDK writes them to the queue"
    tmux select-pane -t "$p_operator" -T "OPERATOR: you are the clinician and the auditor"
    printf 'P_BACKEND=%s\nP_FORWARDER=%s\nP_QUEUE=%s\nP_OPERATOR=%s\n' \
        "$p_backend" "$p_forwarder" "$p_queue" "$p_operator" > "$PANES"

    pane_run "$p_backend" "$BACKEND_CMD"
    sleep 2
    pane_run "$p_forwarder" "$FORWARDER_CMD"
    pane_run "$p_queue" "$WATCH_CMD"
    pane_run "$p_operator" "exec bash --rcfile '$DEMO_DIR/operator.rc' -i"
    tmux select-pane -t "$p_operator"
    echo "demo started. attach with: $DEMO_DIR/demo.sh attach"
}

cmd_attach() {
    need tmux
    tmux has-session -t "$SESSION" 2>/dev/null || { echo "not running: ./demo.sh start"; exit 1; }
    if [ "${1:-}" = "--read-only" ]; then exec tmux attach -r -t "$SESSION"; fi
    exec tmux attach -t "$SESSION"
}

cmd_stop() {
    tmux kill-session -t "$SESSION" 2>/dev/null && echo "stopped" || echo "was not running"
}

# removes the database, the queue and the forwarder state; the signing key stays
cmd_reset() {
    cmd_stop
    rm -rf "$DEMO_STATE/queue" "$DEMO_STATE/forwarder_state" "$DEMO_STATE/audit.db" \
           "$DEMO_STATE/audit.db.bak" "$DEMO_STATE/purge_log.jsonl" "$DEMO_STATE/.panes"
    echo "demo data removed (the signing key was kept)"
}

cmd_status() {
    if tmux has-session -t "$SESSION" 2>/dev/null; then echo "tmux session: running"; else echo "tmux session: not running"; fi
    if python -c "import httpx,sys; sys.exit(0 if httpx.get('$DEMO_URL/events?limit=1', timeout=2).status_code == 200 else 1)" 2>/dev/null; then
        echo "backend: answering at $DEMO_URL"
    else
        echo "backend: not answering at $DEMO_URL"
    fi
}

cmd_outage_stop() {
    # shellcheck disable=SC1090
    source "$PANES"
    tmux send-keys -t "$P_BACKEND" C-c
    echo "backend stopped. the forwarder keeps the events and retries (1 s, 2 s, 4 s ... up to 60 s)"
}

cmd_outage_start() {
    # shellcheck disable=SC1090
    source "$PANES"
    pane_run "$P_BACKEND" "$BACKEND_CMD"
    echo "backend started again. the forwarder delivers what it kept"
}

case "${1:-}" in
    setup)        exec "$DEMO_DIR/setup.sh" ;;
    start)        cmd_start ;;
    attach)       cmd_attach "${2:-}" ;;
    stop)         cmd_stop ;;
    reset)        cmd_reset ;;
    status)       cmd_status ;;
    outage-stop)  cmd_outage_stop ;;
    outage-start) cmd_outage_start ;;
    *)            sed -n '2,3p' "$0"; exit 1 ;;
esac
