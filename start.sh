
#!/data/data/com.termux/files/usr/bin/bash
cd "$(dirname "$0")"

if [ ! -f config.yaml ]; then
    echo "config.yaml not found. Run: bash setup.sh"
    exit 1
fi

STOP=0
BOT_PID=""

cleanup() {
    STOP=1
    if [ -n "$BOT_PID" ] && kill -0 "$BOT_PID" 2>/dev/null; then
        kill -TERM "$BOT_PID" 2>/dev/null || true
        wait "$BOT_PID" 2>/dev/null || true
    fi
    if command -v termux-wake-unlock >/dev/null 2>&1; then
        termux-wake-unlock || true
    fi
    echo ""
    echo "==> Bot stopped cleanly."
    exit 0
}

trap cleanup INT TERM

if command -v termux-wake-lock >/dev/null 2>&1; then
    termux-wake-lock
    echo "==> Wake-lock enabled."
fi

echo "==> Starting Blinkit Hot Wheels Bot (Ctrl+C to stop)..."
echo "==> Logs: $(pwd)/bot.log"

while [ "$STOP" -eq 0 ]; do
    python -u bot.py > >(tee -a bot.log) 2>&1 &
    BOT_PID=$!
    wait "$BOT_PID"
    RC=$?
    BOT_PID=""

    if [ "$STOP" -ne 0 ]; then
        break
    fi

    echo "[$(date '+%Y-%m-%d %H:%M:%S')] Bot exited (code $RC). Restarting in 20s..." | tee -a bot.log
    sleep 20 &
    BOT_PID=$!
    wait "$BOT_PID" 2>/dev/null || true
    BOT_PID=""
done
