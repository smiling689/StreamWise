#!/usr/bin/env bash
# Enhanced live demo: four ABR clients plus a live dashboard.
#
#   throughput  | BBA-0 | fixed:3 | Q-learning
#   + configured/measured bandwidth chart and per-client bitrate/resolution
#
# Usage:
#   scripts/demo_enhanced.sh [trace] [port]
#   SEGMENTS=36 scripts/demo_enhanced.sh
#
# Defaults: traces/demo_shared.txt (30 -> 4 -> 30 Mbit/s shared link), port 9000.
# Designed for a 2560x1440 desktop; override WIN_W/WIN_H/DASH_* if needed.
set -euo pipefail

TRACE=${1:-traces/demo_shared.txt}
PORT=${2:-9000}
SEGMENTS=${SEGMENTS:-36}
WIN_W=${WIN_W:-580}     # visible frame width (including WSLg decoration)
WIN_H=${WIN_H:-380}     # visible frame height (including WSLg decoration)
DASH_X=${DASH_X:-20}
DASH_Y=${DASH_Y:-470}
DASH_W=${DASH_W:-1920}
DASH_H=${DASH_H:-860}
X1=${X1:-20}
X2=${X2:-660}
X3=${X3:-1300}
X4=${X4:-1940}

LOG_DIR=logs/demo-enhanced-$(date +%Y%m%d-%H%M%S)
mkdir -p "$LOG_DIR"

pids=()
cleanup() {
    trap - INT TERM EXIT
    for pid in "${pids[@]}"; do
        kill -INT "$pid" 2>/dev/null || true
    done
    sleep 0.4
    for pid in "${pids[@]}"; do
        kill -TERM "$pid" 2>/dev/null || true
    done
    wait 2>/dev/null || true
    echo "logs: $LOG_DIR"
}
trap cleanup INT TERM EXIT

# ---- server ----------------------------------------------------------------
streamwise-server \
    --port "$PORT" \
    --trace "$TRACE" \
    --shaping-scope global \
    --log-db "$LOG_DIR/server.db" \
    > "$LOG_DIR/server.log" 2>&1 &
server_pid=$!
pids+=("$server_pid")
echo "server log: $LOG_DIR/server.log"

for _ in $(seq 100); do
    if grep -q "listening on" "$LOG_DIR/server.log" 2>/dev/null; then
        break
    fi
    if ! kill -0 "$server_pid" 2>/dev/null; then
        echo "server failed to start; see $LOG_DIR/server.log" >&2
        exit 1
    fi
    sleep 0.1
done

# ---- live dashboard --------------------------------------------------------
python scripts/demo_dashboard.py \
    --trace "$TRACE" \
    --server-db "$LOG_DIR/server.db" \
    --server-log "$LOG_DIR/server.log" \
    --client "throughput:$LOG_DIR/client-throughput.db" \
    --client "bba:$LOG_DIR/client-bba.db" \
    --client "fixed:$LOG_DIR/client-fixed.db" \
    --client "qlearning:$LOG_DIR/client-qlearning.db" \
    --x "$DASH_X" --y "$DASH_Y" \
    --width "$DASH_W" --height "$DASH_H" \
    > "$LOG_DIR/dashboard.log" 2>&1 &
dashboard_pid=$!
pids+=("$dashboard_pid")

# ---- four player windows ---------------------------------------------------
# Under WSLg the visible Windows frame adds ~76 px width and ~97 px height
# around the SDL/ffplay content, so request a smaller content window and let
# demo_layout.py place the visible frame exactly at (X*, 40, WIN_W, WIN_H).
if [ -d /mnt/wslg ]; then
    CONTENT_W=$((WIN_W - 76))
    CONTENT_H=$((WIN_H - 97))
else
    CONTENT_W=$WIN_W
    CONTENT_H=$WIN_H
fi
if [ "$CONTENT_W" -lt 200 ] || [ "$CONTENT_H" -lt 120 ]; then
    echo "WIN_W/WIN_H too small for WSLg decorations" >&2
    exit 2
fi

start_client() {  # key name abr x-position
    local key=$1 name=$2 abr=$3 x=$4
    SDL_VIDEO_WINDOW_POS="${x},40" SDL_VIDEO_CENTERED=0 \
    streamwise-client \
        --port "$PORT" \
        --name "$name" \
        --abr "$abr" \
        --window-pos "$x,40" \
        --window-size "${CONTENT_W}x${CONTENT_H}" \
        --log-db "$LOG_DIR/client-$key.db" \
        ${SEGMENTS:+--segments "$SEGMENTS"} \
        --mute \
        &
    pids+=("$!")
}

start_client throughput client1 throughput "$X1"
start_client bba        client2 buffer    "$X2"
start_client fixed      client3 fixed:3   "$X3"
start_client qlearning  client4 qlearning "$X4"

# Force exact positions/sizes via X11 after the windows appear.
python scripts/demo_layout.py \
    --window "StreamWise - client1:$X1:40:$WIN_W:$WIN_H" \
    --window "StreamWise - client2:$X2:40:$WIN_W:$WIN_H" \
    --window "StreamWise - client3:$X3:40:$WIN_W:$WIN_H" \
    --window "StreamWise - client4:$X4:40:$WIN_W:$WIN_H" \
    --window "live demo dashboard:$DASH_X:$DASH_Y:$DASH_W:$DASH_H" \
    --repeat 60 --interval 0.25 --report \
    > "$LOG_DIR/layout.log" 2>&1 || true

echo "four clients + dashboard started; logs: $LOG_DIR"
echo "press Ctrl-C to stop everything"

# Wait for the clients (the dashboard is stopped by the cleanup trap).
wait "${pids[@]:2}"
