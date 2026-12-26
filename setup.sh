#!/data/data/com.termux/files/usr/bin/bash
set -e
cd "$(dirname "$0")"

BOLD="\033[1m"
DIM="\033[2m"
CYAN="\033[36m"
GREEN="\033[32m"
YELLOW="\033[33m"
RED="\033[31m"
RESET="\033[0m"

clear
echo -e "${CYAN}${BOLD}╭────────────────────────────────────────╮${RESET}"
echo -e "${CYAN}${BOLD}│${RESET}${BOLD}    BLINKIT STOCK CHECKER SETUP    ${RESET}${CYAN}${BOLD}│${RESET}"
echo -e "${CYAN}${BOLD}│${RESET}${GREEN}${BOLD}        Created by Riyanshu Sinh        ${RESET}${CYAN}${BOLD}│${RESET}"
echo -e "${CYAN}${BOLD}│${RESET}${DIM}     Termux Edition • Local & Safe      ${RESET}${CYAN}${BOLD}│${RESET}"
echo -e "${CYAN}${BOLD}╰────────────────────────────────────────╯${RESET}"
echo ""

install_deps() {
    echo -e "${DIM}[1/2] Checking Termux packages (python, curl)...${RESET}"
    pkg update -y >/dev/null 2>&1 || true
    pkg install -y python curl >/dev/null 2>&1 || pkg install -y python curl

    echo -e "${DIM}[2/2] Installing Python libraries...${RESET}"
    pip install -q -r requirements.txt 2>/dev/null || pip install -r requirements.txt

    echo -e "${GREEN}✓ Packages ready!${RESET}"
    sleep 1
}

if ! [ -f config.yaml ] || ! command -v python >/dev/null 2>&1 || ! command -v curl >/dev/null 2>&1 || ! python -c "import yaml" >/dev/null 2>&1; then
    install_deps
fi

MENU_PY=""
TMP_PY=""
trap 'rm -f "$MENU_PY" "$TMP_PY"' EXIT

DO_FULL=1
OFFER_START=1

if [ -f config.yaml ]; then
    MENU_PY="$(mktemp)"
    cat > "$MENU_PY" <<'PYEOF'
import os
import re
import sys
from pathlib import Path
from urllib.parse import urlsplit, urlunsplit
import yaml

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
    "jitter_seconds": 15,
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

def format_interval(seconds):
    mins = seconds / 60.0
    if float(mins).is_integer():
        return f"{seconds}s ({int(mins)} min)"
    return f"{seconds}s ({mins:.1f} min)"

def calc_jitter(interval):
    return min(20, max(5, interval // 12))

def ask_interval(current=180):
    while True:
        raw = input(f"{C}›{X} Interval in seconds {D}(default: {current}):{X} ").strip()
        if not raw:
            return current
        try:
            val = int(raw)
        except ValueError:
            print(f"  {R}!{X} Enter a valid number (e.g. 120, 180, 300).")
            continue
        if val < 60:
            print(f"  {R}!{X} Minimum allowed interval is 60 seconds.")
            continue
        return val

def clean_blinkit_url(raw):
    text = (raw or "").strip()
    if not text:
        return ""
    m = re.search(r"https?://\S+", text, re.I)
    url = m.group(0) if m else text
    url = url.rstrip(".,!?;:)>]\"'")
    if "://" not in url and "blinkit.com" in url.lower():
        url = "https://" + url
    parts = urlsplit(url)
    if not parts.scheme or not parts.netloc:
        return url
    return urlunsplit((parts.scheme.lower(), parts.netloc.lower(), parts.path.rstrip("/"), "", ""))

def url_key(url):
    m = re.search(r"/prid/(\d+)", url or "", re.I)
    if m:
        return f"prid:{m.group(1)}"
    return clean_blinkit_url(url).lower()

def short_url(u):
    m_prid = re.search(r"/prid/(\d+)", u or "", re.I)
    m_slug = re.search(r"/prn/([^/]+)/prid/", u or "", re.I)
    if m_prid:
        prid = m_prid.group(1)
        slug = m_slug.group(1) if m_slug else ""
        if slug and slug.lower() != "x":
            label = re.sub(r"[-_]+", " ", slug).strip().title()
            if len(label) > 26:
                label = label[:23] + "..."
            return f"{label} (prid/{prid})"
        return f"blinkit.../prid/{prid}"
    return u if len(u) <= 32 else f"{u[:14]}...{u[-14:]}"

def mask_token(tok):
    tok = str(tok or "")
    if not tok:
        return "(not set)"
    if len(tok) <= 10:
        return "*" * len(tok)
    return f"{tok[:6]}...{tok[-4:]}"

def ask_yn(prompt):
    while True:
        ans = input(f"{Y}?{X} {prompt} {D}(y/n):{X} ").strip().lower()
        if ans in ("y", "yes"):
            return True
        if ans in ("n", "no"):
            return False
        print(f"  {R}!{X} Please type 'y' or 'n'.")

def save_cfg(cfg):
    cfg_path = Path("config.yaml")
    tmp_path = cfg_path.with_suffix(".tmp")
    tmp_path.write_text(
        yaml.safe_dump(cfg, sort_keys=False, allow_unicode=True),
        encoding="utf-8",
    )
    os.replace(tmp_path, cfg_path)

def get_saved_urls(cfg):
    seen = set()
    urls = []
    for raw in (cfg.get("watch_urls") or []):
        u = clean_blinkit_url(str(raw))
        if not u:
            continue
        k = url_key(u)
        if k not in seen:
            seen.add(k)
            urls.append(u)
    return urls

def show_status(cfg):
    addrs = cfg.get("addresses") or []
    if addrs and isinstance(addrs[0], dict):
        a = addrs[0]
        loc = f"{a.get('name', 'Home')} ({a.get('lat', '?')}, {a.get('lon', '?')})"
    else:
        loc = "Not set"
    tg = ((cfg.get("alerts") or {}).get("telegram") or {})
    tg_info = f"{mask_token(tg.get('bot_token'))} | ID: {tg.get('chat_id') or '?'}"
    interval = int(cfg.get("poll_interval_seconds") or 180)
    urls = get_saved_urls(cfg)
    print(f"  {B}Location :{X} {loc}")
    print(f"  {B}Telegram :{X} {tg_info}")
    print(f"  {B}Interval :{X} Every {format_interval(interval)}")
    if urls:
        print(f"  {B}Mode     :{X} {G}{len(urls)} Specific Car(s) Only{X}")
        for i, u in enumerate(urls, 1):
            print(f"             {D}{i}. {short_url(u)}{X}")
    else:
        print(f"  {B}Mode     :{X} {C}All Hot Wheels (Die-cast){X}")
    print()

def print_final(cfg, changed):
    header("CONFIG UPDATED" if changed else "CONFIG KEPT", "Created by Riyanshu Sinh")
    show_status(cfg)
    print(f"{C}{'─' * (W + 2)}{X}")
    print(f"  {B}1. Test Bot Command:{X}")
    print(f"     {Y}python bot.py --test-alert{X}")
    print()
    print(f"  {B}2. Start Bot Command:{X}")
    print(f"     {G}bash start.sh{X}")
    print(f"{C}{'─' * (W + 2)}{X}\n")

cfg_path = Path("config.yaml")
try:
    raw_cfg = yaml.safe_load(cfg_path.read_text(encoding="utf-8")) or {}
    if not isinstance(raw_cfg, dict):
        sys.exit(20)
except Exception:
    sys.exit(20)

cfg = deep_merge(DEFAULTS, raw_cfg)
changed = False

while True:
    header("QUICK MENU • CONFIG FOUND", "Token, Location & Links stay saved")
    show_status(cfg)
    print(f"  {G}1){X} Add new product link(s)")
    print(f"  {C}2){X} View / remove saved links")
    print(f"  {Y}3){X} Change check interval")
    print(f"  {R}4){X} Full setup again (token, GPS, etc.)")
    print(f"  {D}5){X} Keep config & exit\n")

    choice = input(f"{Y}?{X} Choose option {D}(1-5, default 1):{X} ").strip() or "1"

    if choice == "1":
        header("ADD PRODUCT LINK(S)", "Token, Location & Time untouched")
        urls = get_saved_urls(cfg)
        keys = {url_key(u) for u in urls}
        if urls:
            print(f"{D}Currently tracking:{X}")
            for i, u in enumerate(urls, 1):
                print(f"  {D}{i}. {short_url(u)}{X}")
            print()

        added_here = 0
        while True:
            prompt_lbl = f"New Link #{len(urls) + 1} (Enter to cancel): " if added_here == 0 else f"New Link #{len(urls) + 1}: "
            raw_link = input(f"{C}›{X} {prompt_lbl}").strip()
            if not raw_link:
                if added_here == 0:
                    break
                print(f"  {R}!{X} Enter a valid link.")
                continue
            cleaned = clean_blinkit_url(raw_link)
            if "blinkit.com" not in cleaned.lower():
                print(f"  {Y}!{X} Note: This does not look like a blinkit.com link.")
            k = url_key(cleaned)
            if k in keys:
                print(f"  {Y}!{X} Already saved: {short_url(cleaned)}")
                if added_here == 0:
                    if not ask_yn("Try another link?"):
                        break
                    continue
            else:
                urls.append(cleaned)
                keys.add(k)
                added_here += 1
                print(f"  {G}✓{X} Added #{len(urls)}: {C}{short_url(cleaned)}{X}")
                if cleaned != raw_link:
                    print(f"    {D}Cleaned: {cleaned}{X}")
                print()

            if not ask_yn("Another one to add?"):
                break

        if added_here > 0:
            cfg["search_queries"] = []
            cfg["must_contain"] = []
            cfg["only_if_name_has"] = []
            cfg["watch_urls"] = urls
            save_cfg(cfg)
            changed = True
            print_final(cfg, changed=True)
            sys.exit(0)

    elif choice == "2":
        while True:
            header("MANAGE SAVED LINKS", "Remove by number or Enter to back")
            urls = get_saved_urls(cfg)
            if not urls:
                print(f"  {D}No specific links saved.{X}")
                print(f"  {D}Currently in All Hot Wheels (Die-cast) mode.{X}\n")
                input(f"{D}Press Enter to return...{X}")
                break

            for i, u in enumerate(urls, 1):
                print(f"  {C}{i}){X} {short_url(u)}")
            print(f"\n  {D}a) Remove ALL (switch to All Hot Wheels search){X}")
            sel = input(f"\n{Y}?{X} Number to remove {D}(Enter to back):{X} ").strip().lower()
            if not sel:
                break
            if sel == "a":
                cfg["watch_urls"] = []
                cfg["search_queries"] = ["hot wheels"]
                cfg["must_contain"] = ["hot wheels", "hotwheels"]
                cfg["only_if_name_has"] = ["die cast", "diecast"]
                save_cfg(cfg)
                changed = True
                print(f"\n  {G}✓{X} Switched to All Hot Wheels (Die-cast) search.")
                input(f"{D}Press Enter to continue...{X}")
                break
            try:
                idx = int(sel)
            except ValueError:
                print(f"  {R}!{X} Enter a valid number, 'a', or press Enter.")
                input(f"{D}Press Enter to continue...{X}")
                continue
            if idx < 1 or idx > len(urls):
                print(f"  {R}!{X} Choose between 1 and {len(urls)}.")
                input(f"{D}Press Enter to continue...{X}")
                continue
            removed = urls.pop(idx - 1)
            cfg["watch_urls"] = urls
            if not urls:
                cfg["search_queries"] = ["hot wheels"]
                cfg["must_contain"] = ["hot wheels", "hotwheels"]
                cfg["only_if_name_has"] = ["die cast", "diecast"]
            save_cfg(cfg)
            changed = True
            print(f"\n  {G}✓{X} Removed: {short_url(removed)}")
            if not urls:
                print(f"  {C}i{X} No links left — switched to All Hot Wheels search.")
            input(f"{D}Press Enter to continue...{X}")

    elif choice == "3":
        header("CHANGE CHECK INTERVAL", "Choose how often to check stock")
        cur = int(cfg.get("poll_interval_seconds") or 180)
        print(f"  {B}Current :{X} {format_interval(cur)}\n")
        print(f"{D}• 60  = 1 min   • 120 = 2 min{X}")
        print(f"{D}• 180 = 3 min   • 300 = 5 min (safer){X}\n")
        new_int = ask_interval(current=cur)
        if new_int != cur:
            cfg["poll_interval_seconds"] = new_int
            cfg["jitter_seconds"] = calc_jitter(new_int)
            save_cfg(cfg)
            changed = True
            print(f"\n  {G}✓{X} Updated interval to {format_interval(new_int)}")
        else:
            print(f"\n  {D}Interval kept unchanged ({format_interval(cur)}).{X}")
        input(f"{D}Press Enter to continue...{X}")

    elif choice == "4":
        sys.exit(20)

    elif choice == "5":
        print_final(cfg, changed=changed)
        sys.exit(0 if changed else 10)

    else:
        print(f"  {R}!{X} Enter 1, 2, 3, 4, or 5.")
PYEOF

    RC=0
    python "$MENU_PY" || RC=$?
    if [ "$RC" -eq 0 ]; then
        DO_FULL=0
        OFFER_START=1
    elif [ "$RC" -eq 10 ]; then
        DO_FULL=0
        OFFER_START=0
    elif [ "$RC" -eq 20 ]; then
        DO_FULL=1
        OFFER_START=1
    else
        exit "$RC"
    fi
fi

if [ "$DO_FULL" -eq 1 ]; then
    TMP_PY="$(mktemp)"
    cat > "$TMP_PY" <<'PYEOF'
import os
import re
import sys
from pathlib import Path
from urllib.parse import urlsplit, urlunsplit
import yaml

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
    "jitter_seconds": 15,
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
                print(f"  {R}!{X} 0 is not allowed. Enter exact coordinate.")
                continue
            return val
        except ValueError:
            print(f"  {R}!{X} Enter a valid number (e.g. 19.0760).")

def ask_interval(current=180):
    while True:
        raw = input(f"{C}›{X} Interval in seconds {D}(default: {current}):{X} ").strip()
        if not raw:
            return current
        try:
            val = int(raw)
        except ValueError:
            print(f"  {R}!{X} Enter a valid number (e.g. 120, 180, 300).")
            continue
        if val < 60:
            print(f"  {R}!{X} Minimum allowed interval is 60 seconds.")
            continue
        return val

def format_interval(seconds):
    mins = seconds / 60.0
    if float(mins).is_integer():
        return f"{seconds}s ({int(mins)} min)"
    return f"{seconds}s ({mins:.1f} min)"

def calc_jitter(interval):
    return min(20, max(5, interval // 12))

def ask_nonempty(prompt):
    while True:
        val = input(f"{C}›{X} {prompt}").strip()
        if val:
            return val
        print(f"  {R}!{X} This field cannot be empty.")

def ask_yn(prompt):
    while True:
        ans = input(f"{Y}?{X} {prompt} {D}(y/n):{X} ").strip().lower()
        if ans in ("y", "yes"):
            return True
        if ans in ("n", "no"):
            return False
        print(f"  {R}!{X} Please type 'y' or 'n'.")

def mask_token(tok):
    if len(tok) <= 10:
        return "*" * len(tok)
    return f"{tok[:6]}...{tok[-4:]}"

def clean_blinkit_url(raw):
    text = (raw or "").strip()
    if not text:
        return ""
    m = re.search(r"https?://\S+", text, re.I)
    url = m.group(0) if m else text
    url = url.rstrip(".,!?;:)>]\"'")
    if "://" not in url and "blinkit.com" in url.lower():
        url = "https://" + url
    parts = urlsplit(url)
    if not parts.scheme or not parts.netloc:
        return url
    return urlunsplit((parts.scheme.lower(), parts.netloc.lower(), parts.path.rstrip("/"), "", ""))

def url_key(url):
    m = re.search(r"/prid/(\d+)", url or "", re.I)
    if m:
        return f"prid:{m.group(1)}"
    return clean_blinkit_url(url).lower()

def short_url(u):
    m_prid = re.search(r"/prid/(\d+)", u or "", re.I)
    m_slug = re.search(r"/prn/([^/]+)/prid/", u or "", re.I)
    if m_prid:
        prid = m_prid.group(1)
        slug = m_slug.group(1) if m_slug else ""
        if slug and slug.lower() != "x":
            label = re.sub(r"[-_]+", " ", slug).strip().title()
            if len(label) > 26:
                label = label[:23] + "..."
            return f"{label} (prid/{prid})"
        return f"blinkit.../prid/{prid}"
    return u if len(u) <= 32 else f"{u[:14]}...{u[-14:]}"

tpl = Path("config.example.yaml")
loaded = yaml.safe_load(tpl.read_text(encoding="utf-8")) if tpl.exists() else {}
cfg = deep_merge(DEFAULTS, loaded)

header("STEP 1 OF 4  •  LOCATION", "Enter Google Maps coordinates")
print(f"{D}Tip: Long-press on Google Maps to copy.{X}\n")

label = input(f"{C}›{X} Address Name {D}(default: Home){X}: ").strip() or "Home"
lat = ask_float("Latitude  : ")
lon = ask_float("Longitude : ")
cfg["addresses"] = [{"name": label, "lat": lat, "lon": lon}]

header("STEP 2 OF 4  •  HOT WHEELS", "Skip = All cars | Link = Selected")
print(f"{D}• Blank Enter  -> All die-cast cars{X}")
print(f"{D}• Blinkit Link -> Only those car(s){X}\n")

urls = []
keys = set()
first_raw = input(f"{C}›{X} Specific Link {D}(Enter to skip){X}: ").strip()

if first_raw:
    first = clean_blinkit_url(first_raw)
    if "blinkit.com" not in first.lower():
        print(f"  {Y}!{X} Note: This does not look like a blinkit.com link.")
    urls.append(first)
    keys.add(url_key(first))
    print(f"  {G}✓{X} Added link #1: {C}{short_url(first)}{X}\n")

    while ask_yn("Another one to add?"):
        nxt_raw = ask_nonempty(f"Link #{len(urls) + 1}: ")
        nxt = clean_blinkit_url(nxt_raw)
        if url_key(nxt) in keys:
            print(f"  {Y}!{X} This link is already added.")
            continue
        if "blinkit.com" not in nxt.lower():
            print(f"  {Y}!{X} Note: This does not look like a blinkit.com link.")
        urls.append(nxt)
        keys.add(url_key(nxt))
        print(f"  {G}✓{X} Added link #{len(urls)}: {C}{short_url(nxt)}{X}\n")

    cfg["search_queries"] = []
    cfg["must_contain"] = []
    cfg["only_if_name_has"] = []
    cfg["watch_urls"] = urls
else:
    cfg["search_queries"] = ["hot wheels"]
    cfg["must_contain"] = ["hot wheels", "hotwheels"]
    cfg["only_if_name_has"] = ["die cast", "diecast"]
    cfg["watch_urls"] = []

header("STEP 3 OF 4  •  CHECK INTERVAL", "Choose how often to check stock")
print(f"{D}• 60  = 1 min   • 120 = 2 min{X}")
print(f"{D}• 180 = 3 min   • 300 = 5 min (safer){X}\n")

interval = ask_interval(current=180)
cfg["poll_interval_seconds"] = interval
cfg["jitter_seconds"] = calc_jitter(interval)

header("STEP 4 OF 4  •  TELEGRAM", "Enter bot details for alerts")
print(f"{D}1. @BotFather  -> /newbot -> Bot Token{X}")
print(f"{D}   (Press Start inside your new bot){X}")
print(f"{D}2. @userinfobot -> /start  -> User ID{X}\n")

tg_token = ask_nonempty("Bot Token (from @BotFather): ")
tg_chat = ask_nonempty("User ID   (Chat ID)        : ")

cfg["alerts"]["telegram"].update({
    "enabled": True,
    "bot_token": tg_token,
    "chat_id": str(tg_chat),
})
cfg["alerts"]["termux"]["enabled"] = False

cfg_path = Path("config.yaml")
tmp_path = cfg_path.with_suffix(".tmp")
tmp_path.write_text(
    yaml.safe_dump(cfg, sort_keys=False, allow_unicode=True),
    encoding="utf-8",
)
os.replace(tmp_path, cfg_path)

header("SETUP COMPLETE", "Created by Riyanshu Sinh")
print(f"  {B}Location :{X} {label} ({lat}, {lon})")
if urls:
    print(f"  {B}Mode     :{X} {G}{len(urls)} Specific Car(s) Only{X}")
    for i, u in enumerate(urls, 1):
        print(f"             {D}{i}. {short_url(u)}{X}")
else:
    print(f"  {B}Mode     :{X} {C}All Hot Wheels (Die-cast){X}")
print(f"  {B}Interval :{X} Every {format_interval(interval)}")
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
fi

chmod +x start.sh 2>/dev/null || true

if [ "$OFFER_START" -eq 1 ]; then
    printf "%b?%b Send test alert and start now? %b(y/N):%b " "$YELLOW" "$RESET" "$DIM" "$RESET"
    read -r RUN_NOW
    if [ "$RUN_NOW" = "y" ] || [ "$RUN_NOW" = "Y" ]; then
        echo ""
        echo -e "${CYAN}==> Sending Telegram test alert...${RESET}"
        if python bot.py --test-alert; then
            echo ""
            echo -e "${GREEN}✓ Test successful! Starting bot...${RESET}"
            echo -e "${DIM}  (Created by Riyanshu Sinh | Ctrl+C to stop)${RESET}"
            sleep 1
            exec bash start.sh
        else
            echo ""
            echo -e "${RED}! Test alert failed. Check your Token/User ID.${RESET}"
            echo -e "${DIM}  Run setup again: bash setup.sh${RESET}"
            exit 1
        fi
    fi
fi
