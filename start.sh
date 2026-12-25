#!/data/data/com.termux/files/usr/bin/bash
cd "$(dirname "$0")"

BOLD="\033[1m"
DIM="\033[2m"
CYAN="\033[36m"
GREEN="\033[32m"
YELLOW="\033[33m"
RED="\033[31m"
RESET="\033[0m"

if [ ! -f config.yaml ]; then
    echo -e "${RED}! config.yaml not found.${RESET} Run: ${YELLOW}bash setup.sh${RESET}"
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
    echo -e "${YELLOW}==> Bot stopped cleanly.${RESET}"
    exit 0
}

trap cleanup INT TERM

clear
echo -e "${CYAN}${BOLD}╭────────────────────────────────────────╮${RESET}"
echo -e "${CYAN}${BOLD}│${RESET}${BOLD}       BLINKIT HOT WHEELS CHECKER       ${RESET}${CYAN}${BOLD}│${RESET}"
echo -e "${CYAN}${BOLD}│${RESET}${GREEN}${BOLD}        Created by Riyanshu Sinh        ${RESET}${CYAN}${BOLD}│${RESET}"
echo -e "${CYAN}${BOLD}│${RESET}${DIM}     Termux Edition • Live Monitor      ${RESET}${CYAN}${BOLD}│${RESET}"
echo -e "${CYAN}${BOLD}╰────────────────────────────────────────╯${RESET}"
echo ""

if command -v termux-wake-lock >/dev/null 2>&1; then
    termux-wake-lock
    echo -e "${GREEN}✓${RESET} Wake-lock enabled (keeps running when screen is off)"
fi

echo -e "${CYAN}›${RESET} Status : ${GREEN}Running${RESET} ${DIM}(Press Ctrl + C to stop)${RESET}"
echo -e "${CYAN}›${RESET} Logs   : ${DIM}$(pwd)/bot.log${RESET}"
echo -e "${CYAN}──────────────────────────────────────────${RESET}"
echo ""

while [ "$STOP" -eq 0 ]; do
    python -u bot.py > >(tee -a bot.log) 2>&1 &
    BOT_PID=$!
    wait "$BOT_PID"
    RC=$?
    BOT_PID=""

    if [ "$STOP" -ne 0 ]; then
        break
    fi

    echo -e "[$(date '+%Y-%m-%d %H:%M:%S')] Bot exited (code $RC). Restarting in 20s..." | tee -a bot.log
    sleep 20 &
    BOT_PID=$!
    wait "$BOT_PID" 2>/dev/null || true
    BOT_PID=""
done
