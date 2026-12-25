#!/data/data/com.termux/files/usr/bin/bash
set -e
cd "$(dirname "$0")"

# Clean, minimalist Termux colors
BOLD="\033[1m"
DIM="\033[2m"
CYAN="\033[36m"
GREEN="\033[32m"
YELLOW="\033[33m"
RED="\033[31m"
RESET="\033[0m"

clear
echo -e "${CYAN}${BOLD}╭────────────────────────────────────────╮${RESET}"
echo -e "${CYAN}${BOLD}│${RESET}    ${BOLD}BLINKIT HOT WHEELS CHECKER SETUP${RESET}    ${CYAN}${BOLD}│${RESET}"
echo -e "${CYAN}${BOLD}│${RESET}        ${GREEN}${BOLD}Created by Riyanshu Sinh${RESET}        ${CYAN}${BOLD}│${RESET}"
echo -e "${CYAN}${BOLD}│${RESET}    ${DIM}Termux Edition  •  Local & Safe${RESET}     ${CYAN}${BOLD}│${RESET}"
echo -e "${CYAN}${BOLD}╰────────────────────────────────────────╯${RESET}"
echo ""
echo -e "${DIM}[1/2] Termux packages check ho rahe hain...${RESET}"
pkg update -y >/dev/null 2>&1 || true
pkg install -y python curl >/dev/null 2>&1 || pkg install -y python curl

echo -e "${DIM}[2/2] Python libraries install ho rahi hain...${RESET}"
pip install -q -r requirements.txt 2>/dev/null || pip install -r requirements.txt

echo -e "${GREEN}✓ Packages ready!${RESET}"
sleep 1

if [ -f config.yaml ]; then
    echo ""
    printf "%b?%b config.yaml pehle se hai. Dobara setup? %b(y/N):%b " "$YELLOW" "$RESET" "$DIM" "$RESET"
    read -r REDO
    if [ "$REDO" != "y" ] && [ "$REDO" != "Y" ]; then
        echo ""
        echo -e "${GREEN}✓ Existing config.yaml safe hai.${RESET}"
        echo -e "  Test:  ${YELLOW}python bot.py --test-alert${RESET}"
        echo -e "  Start: ${GREEN}bash start.sh${RESET}"
        echo -e "  ${DIM}Created by Riyanshu Sinh${RESET}"
        exit 0
    fi
fi

TMP_PY="$(mktemp)"
trap 'rm -f "$TMP_PY"' EXIT
cat > "$TMP_PY" <<'PYEOF'
import sys
from pathlib import Path
import yaml

# Minimalist ANSI palette (mobile portrait friendly)
B = "\033[1m"
D = "\033[2m"
C = "\033[36m"
G = "\033[32m"
Y = "\033[33m"
R = "\033[31m"
X = "\033[0m"
W = 40

DEFAULTS = {
    "search_queries": ["hot wheels"],
    "must_contain": ["hot wheels", "hotwheels"],
    "only_if_name_has": ["die cast", "diecast"],
    "watch_urls": [],
    "addresses": [],
    "poll_interval_seconds": 180,
    "jitter_seconds": 10,
    "min_out_of_stock_minutes": 15,
    "warmup_minutes": 10,
    "gone_minutes": 180,
    "failure_alert_threshold": 5,
    "http_client": "auto",
    "request_timeout_seconds": 25,
    "raw_cookie": "",
    "custom_headers": {},
    "alerts": {
        "telegram": {"enabled": True, "bot_token": "", "chat_id": ""},
        "termux": {"enabled": False},
        "twilio": {
            "enabled": False,
            "account_sid": "",
            "auth_token": "",
            "your_number": "+91XXXXXXXXXX",
            "whatsapp": True,
            "whatsapp_from": "whatsapp:+14155238886",
            "call": True,
            "call_from": "+1XXXXXXXXXX",
        },
        "callmebot": {"enabled": False, "phone": "+91XXXXXXXXXX", "apikey": ""},
    },
}

def deep_merge(base, override):
    out = dict(base)
    for k, v in (override or {}).items():
        if isinstance(v, dict) and isinstance(out.get(k), dict):
            out[k] = deep_merge(out[k], v)
        else:
            out[k] = v
    return out

def clear_screen():
    if sys.stdout.isatty():
        print("\033[2J\033[H", end="", flush=True)

def header(title, subtitle=""):
    clear_screen()
    print(f"{C}{B}╭{'─' * W}╮{X}")
    print(f"{C}{B}│{X} {B}{title.center(W - 2)}{X} {C}{B}│{X}")
    if subtitle:
        print(f"{C}{B}│{X} {D}{subtitle.center(W - 2)}{X} {C}{B}│{X}")
    print(f"{C}{B}╰{'─' * W}╯{X}\n")

def ask_float(prompt):
    while True:
        raw = input(f"{C}›{X} {prompt}").strip().rstrip(",")
        try:
            val = float(raw)
            if val == 0:
                print(f"  {R}!{X} 0 allowed nahi hai. Exact value dalein.")
                continue
            return val
        except ValueError:
            print(f"  {R}!{X} Sahi number dalein (e.g. 22.990130).")

def ask_nonempty(prompt):
    while True:
        val = input(f"{C}›{X} {prompt}").strip()
        if val:
            return val
        print(f"  {R}!{X} Ye field khali nahi chhod sakte.")

def ask_yn(prompt):
    while True:
        ans = input(f"{Y}?{X} {prompt} {D}(y/n):{X} ").strip().lower()
        if ans in ("y", "yes"):
            return True
        if ans in ("n", "no"):
            return False
        print(f"  {R}!{X} Sirf 'y' ya 'n' type karein.")

def mask_token(tok):
    if len(tok) <= 10:
        return "*" * len(tok)
    return f"{tok[:6]}...{tok[-4:]}"

def short_url(u):
    if "/prid/" in u:
        return "blinkit.../prid/" + u.split("/prid/")[-1].split("?")[0][:16]
    return u if len(u) <= 32 else f"{u[:14]}...{u[-14:]}"

tpl = Path("config.example.yaml")
loaded = yaml.safe_load(tpl.read_text(encoding="utf-8")) if tpl.exists() else {}
cfg = deep_merge(DEFAULTS, loaded)

# --- STEP 1: ADDRESS & COORDINATES ---
header("STEP 1 OF 3  •  LOCATION", "Google Maps coordinates enter karein")
print(f"{D}Tip: Maps par long-press karke copy karein.{X}\n")

label = input(f"{C}›{X} Address Name {D}(default: Home){X}: ").strip() or "Home"
lat = ask_float("Latitude  : ")
lon = ask_float("Longitude : ")
cfg["addresses"] = [{"name": label, "lat": lat, "lon": lon}]

# --- STEP 2: HOT WHEELS LINK(S) ---
header("STEP 2 OF 3  •  HOT WHEELS", "Skip = Sab cars | Link = Sirf wahi")
print(f"{D}• Blank Enter  -> Sab die-cast cars{X}")
print(f"{D}• Blinkit Link -> Sirf wahi car(s){X}\n")

urls = []
first = input(f"{C}›{X} Specific Link {D}(Enter to skip){X}: ").strip()

if first:
    if "blinkit.com" not in first.lower():
        print(f"  {Y}!{X} Note: Ye blinkit.com link nahi lag raha.")
    urls.append(first)
    print(f"  {G}✓{X} Added link #1\n")

    while ask_yn("Another one to add?"):
        nxt = ask_nonempty(f"Link #{len(urls) + 1}: ")
        if nxt in urls:
            print(f"  {Y}!{X} Ye link pehle hi add ho chuka hai.")
            continue
        if "blinkit.com" not in nxt.lower():
            print(f"  {Y}!{X} Note: Ye blinkit.com link nahi lag raha.")
        urls.append(nxt)
        print(f"  {G}✓{X} Added link #{len(urls)}\n")

    cfg["search_queries"] = []
    cfg["must_contain"] = []
    cfg["only_if_name_has"] = []
    cfg["watch_urls"] = urls
else:
    cfg["search_queries"] = ["hot wheels"]
    cfg["must_contain"] = ["hot wheels", "hotwheels"]
    cfg["only_if_name_has"] = ["die cast", "diecast"]
    cfg["watch_urls"] = []

# --- STEP 3: TELEGRAM ALERTS ---
header("STEP 3 OF 3  •  TELEGRAM", "Alert ke liye bot details dalein")
print(f"{D}1. @BotFather  -> /newbot -> Bot Token{X}")
print(f"{D}   (Naye bot me Start zaroor dabayein){X}")
print(f"{D}2. @userinfobot -> /start  -> User ID{X}\n")

tg_token = ask_nonempty("Bot Token (from @BotFather): ")
tg_chat = ask_nonempty("User ID   (Chat ID)        : ")

cfg["alerts"]["telegram"].update({
    "enabled": True,
    "bot_token": tg_token,
    "chat_id": str(tg_chat),
})
cfg["alerts"]["termux"]["enabled"] = False
cfg["poll_interval_seconds"] = 180

Path("config.yaml").write_text(
    yaml.safe_dump(cfg, sort_keys=False, allow_unicode=True),
    encoding="utf-8",
)

# --- FINAL SUMMARY SCREEN ---
header("SETUP COMPLETE", "Created by Riyanshu Sinh")
print(f"  {B}Location :{X} {label} ({lat}, {lon})")
if urls:
    print(f"  {B}Mode     :{X} {G}{len(urls)} Specific Car(s) Only{X}")
    for i, u in enumerate(urls, 1):
        print(f"             {D}{i}. {short_url(u)}{X}")
else:
    print(f"  {B}Mode     :{X} {C}All Hot Wheels (Die-cast){X}")
print(f"  {B}Interval :{X} Har 3 minute (180s)")
print(f"  {B}Telegram :{X} {mask_token(tg_token)} | ID: {tg_chat}")
print()
print(f"{C}{'─' * (W + 2)}{X}")
print(f"  {B}1. Test Bot Command:{X}")
print(f"     {Y}python bot.py --test-alert{X}")
print()
print(f"  {B}2. Start Bot Command:{X}")
print(f"     {G}bash start.sh{X}")
print(f"{C}{'─' * (W + 2)}{X}\n")
PYEOF
python "$TMP_PY"
chmod +x start.sh 2>/dev/null || true

printf "%b?%b Test alert bhejkar start karein? %b(y/N):%b " "$YELLOW" "$RESET" "$DIM" "$RESET"
read -r RUN_NOW
if [ "$RUN_NOW" = "y" ] || [ "$RUN_NOW" = "Y" ]; then
    echo ""
    echo -e "${CYAN}==> Telegram test alert bhej rahe hain...${RESET}"
    if python bot.py --test-alert; then
        echo ""
        echo -e "${GREEN}✓ Test OK! Bot start ho raha hai...${RESET}"
        echo -e "${DIM}  (Created by Riyanshu Sinh | Ctrl+C to stop)${RESET}"
        sleep 1
        exec bash start.sh
    else
        echo ""
        echo -e "${RED}! Test alert fail hua. Token/User ID check karein.${RESET}"
        echo -e "${DIM}  Dobara setup: bash setup.sh${RESET}"
        exit 1
    fi
fi
