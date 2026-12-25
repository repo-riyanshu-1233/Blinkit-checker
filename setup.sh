
#!/data/data/com.termux/files/usr/bin/bash
set -e
cd "$(dirname "$0")"

echo "==> Installing Termux packages (python, curl)..."
pkg update -y
pkg install -y python curl

echo "==> Installing Python libraries..."
pip install -r requirements.txt

echo ""
if [ -f config.yaml ]; then
    read -r -p "config.yaml already exists. Reconfigure? (y/N): " REDO
else
    REDO="y"
fi

if [ "$REDO" = "y" ] || [ "$REDO" = "Y" ]; then
    TMP_PY="$(mktemp)"
    trap 'rm -f "$TMP_PY"' EXIT
    cat > "$TMP_PY" <<'PYEOF'
from pathlib import Path
import yaml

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

def ask_float(prompt):
    while True:
        raw = input(prompt).strip().rstrip(",")
        try:
            val = float(raw)
            if val == 0:
                print("0 is not allowed. Copy exact coordinates from Google Maps.")
                continue
            return val
        except ValueError:
            print("Enter a valid decimal number (e.g. 19.0760).")

def ask_nonempty(prompt):
    while True:
        val = input(prompt).strip()
        if val:
            return val
        print("This field cannot be empty.")

tpl = Path("config.example.yaml")
loaded = yaml.safe_load(tpl.read_text(encoding="utf-8")) if tpl.exists() else {}
cfg = deep_merge(DEFAULTS, loaded)

print("\n=== Blinkit Hot Wheels Bot Setup ===")
addrs = []
while True:
    label = input("Address label (default: Home): ").strip() or "Home"
    lat = ask_float(f"{label} Latitude (from Google Maps): ")
    lon = ask_float(f"{label} Longitude (from Google Maps): ")
    addrs.append({"name": label, "lat": lat, "lon": lon})
    if input("Add another address? (y/N): ").strip().lower() != "y":
        break

cfg["addresses"] = addrs

interval_raw = input("Check interval in seconds (default: 180 = 3 min, min: 45): ").strip()
try:
    cfg["poll_interval_seconds"] = max(45, int(interval_raw)) if interval_raw else 180
except ValueError:
    cfg["poll_interval_seconds"] = 180

if input("Track only single die-cast cars? (Y/n): ").strip().lower() == "n":
    cfg["only_if_name_has"] = []
else:
    cfg["only_if_name_has"] = ["die cast", "diecast"]

urls_raw = input("Specific Blinkit product URLs (comma-separated, Enter to skip): ").strip()
cfg["watch_urls"] = [u.strip() for u in urls_raw.split(",") if u.strip()] if urls_raw else []

print("\n--- Telegram Alerts ---")
print("1. Open @BotFather -> /newbot -> copy Bot Token -> press Start in your new bot.")
print("2. Open @userinfobot -> /start -> copy your numeric Chat ID.")
tg_token = ask_nonempty("Telegram Bot Token: ")
tg_chat = ask_nonempty("Telegram Chat ID: ")

cfg["alerts"]["telegram"].update({
    "enabled": True,
    "bot_token": tg_token,
    "chat_id": str(tg_chat),
})

use_termux = input("Also enable Termux:API phone notification? (y/N): ").strip().lower() == "y"
cfg["alerts"]["termux"]["enabled"] = use_termux

Path("config.yaml").write_text(
    yaml.safe_dump(cfg, sort_keys=False, allow_unicode=True),
    encoding="utf-8",
)
print("\n==> Saved config.yaml locally on your phone (never commit this file).")
PYEOF
    python "$TMP_PY"
fi

chmod +x start.sh 2>/dev/null || true

echo ""
echo "==> Setup complete! Next commands:"
echo "  1) python bot.py --test-alert"
echo "  2) python bot.py --once"
echo "  3) bash start.sh"
