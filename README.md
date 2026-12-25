# Blinkit Hot Wheels Stock Alert Bot — Setup Guide

A lightweight Android (**Termux**) bot that monitors Blinkit for Hot Wheels stock on your local Indian internet connection and sends **Telegram** alerts (plus optional **Termux:API** phone notifications) when new cars arrive or come back in stock.

No personal tokens, chat IDs, or addresses are stored in this repository. Every user enters their own details locally during setup.

---

## Step 1: Collect Required Details

Before running the commands, keep these ready:

1. **Termux App** — Install **Termux** from F-Droid.
2. **Telegram Bot Token**
   - Open Telegram and search for **@BotFather**.
   - Send `/newbot`, choose a name and username, and copy the **Bot Token**.
   - Open your newly created bot's chat and press **Start** (required so the bot can message you).
3. **Telegram Chat ID**
   - Search for **@userinfobot** on Telegram and send `/start`.
   - Copy your numeric **Id**.
4. **Delivery Coordinates (`lat`, `lon`)**
   - Open **Google Maps** and long-press your exact delivery location.
   - Copy the two decimal numbers shown (Latitude and Longitude).
5. *(Optional)* **Phone Notifications** — Install the **Termux:API** app from F-Droid if you want native Android notifications alongside Telegram.

---

## Step 2: Download the Bot in Termux

Open Termux and run:

```bash
pkg update -y && pkg install -y git
git clone [https://github.com/repo-riyanshu-1233/Blinkit-checker.git](https://github.com/repo-riyanshu-1233/Blinkit-checker.git) ~/blinkit-bot
cd ~/blinkit-bot
```

*(If you want optional native phone notifications too, also run `pkg install -y termux-api`.)*

---

## Step 3: Run Interactive Setup

Start the setup wizard:

```bash
bash setup.sh
```

It automatically installs `python`, `curl`, and the Python packages from `requirements.txt`, then asks you for:

- **Address label** — Name shown in alerts (default: `Home`).
- **Latitude & Longitude** — Paste from Google Maps (trailing commas are removed automatically). You can also add multiple addresses.
- **Check interval (seconds)** — Default is `180` (every 3 minutes; minimum allowed is `45`).
- **Filter mode** — Choose `Y` to track only single die-cast cars, or `n` to track all Hot Wheels items.
- **Specific product URLs** *(optional)* — Comma-separated Blinkit product links, or press **Enter** to skip.
- **Telegram Bot Token & Chat ID** — Paste the details from Step 1.
- **Termux:API notifications** — Choose `y` or `N`.

All settings are saved locally to `config.yaml` on your phone. No manual YAML editing is needed.

---

## Step 4: Test Before Starting

Run both checks one by one:

```bash
python bot.py --test-alert
```
Confirm you receive a test alert on Telegram.

```bash
python bot.py --once
```
Confirm the bot performs a stock check without errors.

---

## Step 5: Start Continuous Monitoring

```bash
bash start.sh
```

How it works after starting:
- **Wake-lock** is enabled automatically so checks continue when your screen is off.
- **Warmup window (10 min):** For the first 10 minutes, the bot learns current stock before sending restock alerts (`warmup_minutes: 10`).
- **Restock alerts:** You get notified when a new car appears or returns after being out of stock for at least 15 minutes (`min_out_of_stock_minutes: 15`).
- **Auto-restart:** If a network drop or error stops the bot, `start.sh` restarts it after 20 seconds.

---

## Step 6: Keep Termux Alive in the Background

On Android phones, do the following so the system does not kill the bot:

- Set **Settings → Apps → Termux → Battery** to **Unrestricted**.
- Enable **Autostart** for Termux (if your phone brand has this option).
- Open **Recents** and **Lock** the Termux window.
- Minimize Termux using the **Home** button — do **not** swipe it away or tap **Exit** in the notification.

---

## Managing the Bot

- **View live logs:** Swipe from the left edge in Termux → **New Session**, then run:
  ```bash
  tail -f ~/blinkit-bot/bot.log
  ```
- **Stop the bot:** Press `Ctrl + C` in the session where `start.sh` is running (stops the bot and releases wake-lock cleanly).
- **Change address, interval, or token:** Run `bash setup.sh` again and press `y` when asked to reconfigure.
- **Update the bot later:**
  ```bash
  cd ~/blinkit-bot && git pull
  ```

---

## Troubleshooting

| Problem | Fix |
| :--- | :--- |
| Telegram test alert doesn't arrive | Open your bot in Telegram and press **Start**, then verify your token and numeric Chat ID via `bash setup.sh`. |
| `Installing pip is forbidden` error | Do not upgrade `pip` in Termux. Use `bash setup.sh` or `pip install -r requirements.txt` directly. |
| `config.yaml not found` | Run `bash setup.sh` first to generate it. |
| `yaml.scanner.ScannerError` | Avoid editing `config.yaml` manually; re-run `bash setup.sh` and choose `y` to overwrite cleanly. |
| `403` error or `0 results` | Turn off any VPN and run on normal Indian mobile data or home Wi-Fi. |
| Bot stops after closing phone | Minimize with **Home** instead of swiping Termux closed, and keep Battery set to **Unrestricted**. |

---

## Privacy & Security

Never share or commit `config.yaml`, `state.json`, `bot.log`, or `dumps/` — keep them excluded in `.gitignore`. If your Telegram bot token is ever exposed, open **@BotFather**, send `/revoke` to generate a new token, and re-run `bash setup.sh`.
