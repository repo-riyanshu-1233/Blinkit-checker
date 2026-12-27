#!/usr/bin/env python3
import argparse
import asyncio
import json
import logging
import os
import random
import re
import select
import subprocess
import sys
import threading
import time
from pathlib import Path
from urllib.parse import quote, urlsplit, urlunsplit

import requests
import yaml

try:
    from playwright.async_api import async_playwright
except Exception:
    async_playwright = None

HERE = Path(__file__).resolve().parent
CONFIG_FILE = HERE / "config.yaml"
STATE_FILE = HERE / "state.json"
DUMP_DIR = HERE / "dumps"
BLINKIT = "https://blinkit.com"

MIN_INTERVAL_SECONDS = 40
DEFAULT_INTERVAL_SECONDS = 60
BOLD = "\033[1m"
DIM = "\033[2m"
CYAN = "\033[36m"
GREEN = "\033[32m"
YELLOW = "\033[33m"
RED = "\033[31m"
RESET = "\033[0m"

BLOCK_STATUSES = (403, 429, 503)
STRONG_BLOCK_MARKERS = (
    "access denied",
    "you have been blocked",
    "cf-browser-verification",
    "attention required! | cloudflare",
    "verify you are human",
    "captcha-delivery",
    "bot protection",
)
SOFT_BLOCK_MARKERS = (
    "too many requests",
    "rate limit",
    "enable javascript and cookies",
)

log = logging.getLogger("hotwheels")


class RateLimitError(RuntimeError):
    pass


class RuntimeSettings:
    def __init__(self, interval, jitter):
        self.interval = max(MIN_INTERVAL_SECONDS, int(interval))
        self.jitter = max(0, int(jitter))
        self.lock = asyncio.Lock()
        self.stop_event = threading.Event()
        self.rate_limit_alerted = False
        self.cooldown_until = 0.0
        self.last_prompt_at = 0.0


def format_interval(seconds):
    mins = seconds / 60.0
    if float(mins).is_integer():
        return f"{seconds}s ({int(mins)} min)"
    return f"{seconds}s ({mins:.1f} min)"


def calc_jitter(interval):
    return min(15, max(3, interval // 10))


def _replace_yaml_scalar(text, key, value):
    pattern = re.compile(rf"^([ \t]*{re.escape(key)}[ \t]*:[ \t]*)([^#\r\n]*?)([ \t]*#.*)?$", re.M)
    if pattern.search(text):
        return pattern.sub(lambda m: f"{m.group(1)}{value}{m.group(3) or ''}", text, count=1)
    suffix = "" if text.endswith("\n") or not text else "\n"
    return f"{text}{suffix}{key}: {value}\n"


def update_config_interval(cfg, new_interval):
    new_interval = max(MIN_INTERVAL_SECONDS, int(new_interval))
    new_jitter = calc_jitter(new_interval)
    raw = CONFIG_FILE.read_text(encoding="utf-8") if CONFIG_FILE.exists() else ""
    updated = _replace_yaml_scalar(raw, "poll_interval_seconds", new_interval)
    updated = _replace_yaml_scalar(updated, "jitter_seconds", new_jitter)
    try:
        parsed = yaml.safe_load(updated)
        if not isinstance(parsed, dict):
            raise ValueError("Invalid YAML after update")
    except Exception:
        cfg_copy = dict(cfg)
        cfg_copy["poll_interval_seconds"] = new_interval
        cfg_copy["jitter_seconds"] = new_jitter
        updated = yaml.safe_dump(cfg_copy, sort_keys=False, allow_unicode=True)

    tmp = CONFIG_FILE.with_suffix(".tmp")
    tmp.write_text(updated, encoding="utf-8")
    os.replace(tmp, CONFIG_FILE)
    cfg["poll_interval_seconds"] = new_interval
    cfg["jitter_seconds"] = new_jitter
    return new_interval, new_jitter


def read_line_timeout(timeout_sec, stop_event):
    deadline = time.time() + timeout_sec
    while not stop_event.is_set() and time.time() < deadline:
        remaining = min(0.5, max(0.05, deadline - time.time()))
        try:
            ready, _, _ = select.select([sys.stdin], [], [], remaining)
        except (ValueError, OSError):
            return None
        if ready:
            line = sys.stdin.readline()
            if line == "":
                return None
            return line.strip()
    return None


def _prompt_interval_sync(cfg, current_interval, wait_seconds, stop_event, is_rate_limit=True):
    print("")
    if is_rate_limit:
        print(f"{RED}{BOLD}╭────────────────────────────────────────╮{RESET}")
        print(f"{RED}{BOLD}│{RESET}{YELLOW}{BOLD}    Rate limit! Please increase time    {RESET}{RED}{BOLD}│{RESET}")
        print(f"{RED}{BOLD}│{RESET}{YELLOW}{BOLD}               intervals.               {RESET}{RED}{BOLD}│{RESET}")
        print(f"{RED}{BOLD}╰────────────────────────────────────────╯{RESET}")
    else:
        print(f"{CYAN}{BOLD}╭────────────────────────────────────────╮{RESET}")
        print(f"{CYAN}{BOLD}│{RESET}{BOLD}          SET CHECK INTERVAL            {RESET}{CYAN}{BOLD}│{RESET}")
        print(f"{CYAN}{BOLD}╰────────────────────────────────────────╯{RESET}")
    print(f"  {CYAN}›{RESET} Current interval: {BOLD}{format_interval(current_interval)}{RESET}", flush=True)

    if not sys.stdin.isatty():
        print(f"  {DIM}Run 'python bot.py --set-interval' to change interval.{RESET}\n", flush=True)
        return current_interval, None, False

    deadline = time.time() + wait_seconds if wait_seconds else None
    while not stop_event.is_set():
        if deadline is not None:
            remaining = int(deadline - time.time())
            if remaining <= 0:
                print("")
                log.info("No input received. Keeping current interval: %s", format_interval(current_interval))
                return current_interval, None, False
            hint = f"min {MIN_INTERVAL_SECONDS}, Enter to keep, {remaining}s"
            prompt_timeout = remaining
        else:
            hint = f"min {MIN_INTERVAL_SECONDS}, Enter to keep"
            prompt_timeout = 300

        print(f"{YELLOW}?{RESET} New interval in seconds {DIM}({hint}){RESET}: ", end="", flush=True)
        raw = read_line_timeout(prompt_timeout, stop_event)
        if stop_event.is_set():
            return current_interval, None, False
        if raw is None:
            print("")
            log.info("No input received. Keeping current interval: %s", format_interval(current_interval))
            return current_interval, None, False
        if raw == "" or raw.lower() in ("n", "no"):
            log.info("Keeping current interval: %s", format_interval(current_interval))
            return current_interval, None, False
        try:
            new_val = int(raw)
        except ValueError:
            print(f"  {RED}!{RESET} Enter a valid number in seconds (e.g. 40, 60, 120).", flush=True)
            continue
        if new_val < MIN_INTERVAL_SECONDS:
            print(f"  {RED}!{RESET} Minimum allowed interval is {MIN_INTERVAL_SECONDS} seconds.", flush=True)
            continue
        saved_interval, saved_jitter = update_config_interval(cfg, new_val)
        print(f"  {GREEN}✓{RESET} Interval updated to {BOLD}{format_interval(saved_interval)}{RESET} (jitter 0..{saved_jitter}s) and saved.", flush=True)
        if is_rate_limit and saved_interval <= current_interval:
            print(f"  {YELLOW}!{RESET} Tip: Set higher than {current_interval}s if rate limit continues.", flush=True)
        print("", flush=True)
        return saved_interval, saved_jitter, True

    return current_interval, None, False


async def handle_rate_limit(cfg, settings, addr_name, err_msg, once=False):
    async with settings.lock:
        now = time.time()
        if not once and settings.last_prompt_at and (now - settings.last_prompt_at) < 45:
            return
        settings.last_prompt_at = now
        log.warning("[%s] Rate limit! Please increase time intervals. (%s)", addr_name, err_msg)

        send_alerts(
            cfg,
            "Blinkit Bot Rate Limit",
            [
                "Rate limit! Please increase time intervals.",
                f"Address: {addr_name}",
                f"Current interval: {format_interval(settings.interval)}",
                f"Error: {err_msg}",
            ],
            call=False,
        )

        loop = asyncio.get_running_loop()
        new_interval, new_jitter, updated = await loop.run_in_executor(
            None,
            _prompt_interval_sync,
            cfg,
            settings.interval,
            60,
            settings.stop_event,
            True,
        )
        if updated:
            settings.interval = new_interval
            settings.jitter = new_jitter
            settings.rate_limit_alerted = False
            cooldown = new_interval
        else:
            cooldown = max(settings.interval, 120)
        settings.cooldown_until = time.time() + cooldown
        if not once:
            log.info("All addresses paused for %ds (%s cooldown).", cooldown, "new interval" if updated else "rate-limit")


def check_block_text(text, has_products=False):
    low = (text or "").lower()
    for m in STRONG_BLOCK_MARKERS:
        if m in low:
            return m
    if not has_products or len(low) < 1500:
        for m in SOFT_BLOCK_MARKERS:
            if m in low:
                return m
    return None


def normalize_url(raw):
    text = (raw or "").strip()
    if not text:
        return ""
    if "://" not in text and "blinkit.com" in text.lower():
        text = "https://" + text
    parts = urlsplit(text)
    if not parts.scheme or not parts.netloc:
        return text
    return urlunsplit((parts.scheme.lower(), parts.netloc.lower(), parts.path.rstrip("/"), "", ""))


def extract_prid(url):
    m = re.search(r"/prid/(\d+)", url or "", re.I)
    return m.group(1) if m else None


def load_config():
    if not CONFIG_FILE.exists():
        sys.exit("config.yaml not found. Copy config.example.yaml to config.yaml and fill it in.")
    cfg = yaml.safe_load(CONFIG_FILE.read_text(encoding="utf-8")) or {}
    problems = []
    addrs = cfg.get("addresses") or []
    if not addrs:
        problems.append("add at least one address under 'addresses:'")
    for a in addrs:
        try:
            lat, lon = float(a.get("lat")), float(a.get("lon"))
        except (TypeError, ValueError):
            problems.append(f"address '{a.get('name')}' needs numeric lat and lon")
            continue
        if lat == 0 or lon == 0:
            problems.append(f"address '{a.get('name')}' still has placeholder coordinates (0, 0)")
    al = cfg.get("alerts") or {}
    if not any((al.get(c) or {}).get("enabled") for c in ("telegram", "twilio", "callmebot")):
        problems.append("turn on at least one alert channel under 'alerts:' (Telegram is easiest)")
    tg = al.get("telegram") or {}
    if tg.get("enabled") and (not tg.get("bot_token") or "PASTE" in str(tg.get("bot_token"))
                              or not tg.get("chat_id") or "PASTE" in str(tg.get("chat_id"))):
        problems.append("Telegram is enabled but bot_token / chat_id are not filled in")
    if problems:
        sys.exit("config.yaml needs fixing:\n  - " + "\n  - ".join(problems))
    return cfg


def load_state():
    if STATE_FILE.exists():
        try:
            return json.loads(STATE_FILE.read_text(encoding="utf-8"))
        except Exception:
            pass
    return {}


def save_state(state):
    tmp = STATE_FILE.with_suffix(".tmp")
    tmp.write_text(json.dumps(state, indent=2), encoding="utf-8")
    os.replace(tmp, STATE_FILE)


NAME_KEYS = ("name", "display_name", "product_name", "title")
ID_KEYS = ("product_id", "prid", "identity", "id", "pid")


def _text(v):
    if isinstance(v, str):
        return v
    if isinstance(v, dict):
        for k in ("text", "title", "value", "name"):
            if isinstance(v.get(k), str):
                return v[k]
    return None


def _ident(d):
    for k in ID_KEYS:
        v = d.get(k)
        if isinstance(v, (int, str)) and str(v).strip():
            return str(v)
        if isinstance(v, dict):
            inner = v.get("id") or v.get("product_id")
            if inner:
                return str(inner)
    return None


def _in_stock(d):
    for k in ("inventory", "available_quantity", "quantity_available", "max_allowed_quantity"):
        v = d.get(k)
        if isinstance(v, (int, float)) and not isinstance(v, bool):
            return v > 0
    for k in ("is_sold_out", "sold_out", "out_of_stock", "is_out_of_stock", "oos", "coming_soon", "is_coming_soon"):
        v = d.get(k)
        if isinstance(v, bool):
            return not v
    for k in ("in_stock", "is_in_stock", "available", "is_available"):
        v = d.get(k)
        if isinstance(v, bool):
            return v
    v = d.get("product_state") or d.get("state") or d.get("stock_status")
    if isinstance(v, str):
        v = v.lower()
        if "out" in v or "sold" in v or "unavailable" in v or "coming" in v:
            return False
        if "avail" in v or "in_stock" in v:
            return True
    return None


def _price(d):
    for k in ("price", "normal_price", "offer_price", "selling_price", "mrp"):
        t = _text(d.get(k)) if not isinstance(d.get(k), (int, float)) else str(d.get(k))
        if t:
            return t
    return ""


def extract_products(obj, terms, out):
    if isinstance(obj, dict):
        name = None
        for k in NAME_KEYS:
            name = _text(obj.get(k))
            if name:
                break
        pid = _ident(obj)
        if name and pid and any(t in name.lower() for t in terms):
            stock = _in_stock(obj)
            if stock is None:
                for v in obj.values():
                    if isinstance(v, dict):
                        stock = _in_stock(v)
                        if stock is not None:
                            break
            prev = out.get(pid)
            if prev is None or (prev["in_stock"] is None and stock is not None):
                out[pid] = {"id": pid, "name": name.strip(), "in_stock": stock, "price": _price(obj)}
        for v in obj.values():
            extract_products(v, terms, out)
    elif isinstance(obj, list):
        for v in obj:
            extract_products(v, terms, out)


DOM_SCRAPE_JS = r"""
(terms) => {
  const res = [];
  const seen = new Set();
  const nodes = Array.from(document.querySelectorAll('div, a'));
  for (const n of nodes) {
    const own = Array.from(n.childNodes).filter(c => c.nodeType === 3).map(c => c.textContent).join(' ').trim();
    if (!own) continue;
    const t = own;
    if (t.length > 300) continue;
    const low = t.toLowerCase();
    if (!terms.some(x => low.includes(x))) continue;
    let card = n, hops = 0;
    while (card && hops < 8) {
      const ct = (card.innerText || '');
      if (/\bADD\b/.test(ct) || /out of stock|coming soon/i.test(ct) || /notify/i.test(ct)) break;
      card = card.parentElement; hops++;
    }
    if (!card) continue;
    const ct = card.innerText || '';
    const nameLine = t.split('\n').find(l => terms.some(x => l.toLowerCase().includes(x))) || t;
    if (seen.has(nameLine)) continue;
    seen.add(nameLine);
    const oos = /out of stock|notify me|sold out|coming soon/i.test(ct);
    const add = /\bADD\b/.test(ct);
    const price = (ct.match(/₹\s?\d[\d,]*/) || [''])[0];
    res.push({ name: nameLine, in_stock: oos ? false : (add ? true : null), price });
  }
  return res;
}
"""


PRODUCT_PAGE_JS = r"""
() => {
  const h = document.querySelector('h1');
  const name = h ? h.innerText.trim() : '';
  const body = document.body.innerText || '';
  let start = name ? body.indexOf(name) : 0;
  if (start < 0) start = 0;
  let end = body.toLowerCase().indexOf('why shop from blinkit', start);
  if (end < 0) end = start + 600;
  const seg = body.slice(start, end);
  const oos = /coming soon|out of stock|notify me|sold out|currently unavailable/i.test(seg);
  const add = /add to cart/i.test(seg) || /\bADD\b/.test(seg);
  const price = (seg.match(/₹\s?\d[\d,]*/) || [''])[0];
  return { name, in_stock: oos ? false : (add ? true : null), price };
}
"""


def _extract_ld_json_stock(html):
    name = ""
    price = ""
    in_stock = None
    for m in re.finditer(r'<script[^>]+type=["\']application/ld\+json["\'][^>]*>(.*?)</script>', html or "", re.I | re.S):
        raw = m.group(1).strip()
        if not raw:
            continue
        try:
            data = json.loads(raw)
        except Exception:
            continue
        stack = data if isinstance(data, list) else [data]
        while stack:
            obj = stack.pop(0)
            if isinstance(obj, dict):
                otype = obj.get("@type")
                types = otype if isinstance(otype, list) else [otype]
                if any(str(t).lower() == "product" for t in types):
                    if not name and obj.get("name"):
                        name = str(obj["name"]).strip()
                    offers = obj.get("offers")
                    if isinstance(offers, list) and offers:
                        offers = offers[0]
                    if isinstance(offers, dict):
                        if not price and offers.get("price") is not None:
                            price = f"₹{offers['price']}"
                        avail = str(offers.get("availability") or "").lower()
                        if "instock" in avail:
                            in_stock = True
                        elif "outofstock" in avail or "soldout" in avail or "preorder" in avail:
                            in_stock = False
                graph = obj.get("@graph")
                if isinstance(graph, list):
                    stack.extend(graph)
            elif isinstance(obj, list):
                stack.extend(obj)
    return name, price, in_stock


def parse_html_product(html, url):
    ld_name, ld_price, ld_stock = _extract_ld_json_stock(html)
    m_h1 = re.search(r"<h1[^>]*>(.*?)</h1>", html or "", re.I | re.S)
    name = re.sub(r"<[^>]+>", " ", m_h1.group(1)).strip() if m_h1 else ""
    name = re.sub(r"\s+", " ", name)
    if not name and ld_name:
        name = ld_name
    if not name:
        m_title = re.search(r"<title[^>]*>(.*?)</title>", html or "", re.I | re.S)
        if m_title:
            title = re.sub(r"\s*[-|]\s*blinkit.*$", "", re.sub(r"\s+", " ", m_title.group(1)).strip(), flags=re.I)
            if title and "access denied" not in title.lower():
                name = title

    clean_html = re.sub(r"<(script|style|noscript)[^>]*>.*?</\1>", " ", html or "", flags=re.I | re.S)
    text = re.sub(r"<[^>]+>", " ", clean_html)
    text = re.sub(r"\s+", " ", text)

    start = text.lower().find(name.lower()) if name else -1
    if start < 0:
        start = 0
    end = text.lower().find("why shop from blinkit", start)
    if end < 0:
        end = start + 800
    seg = text[start:end]

    in_stock = ld_stock
    if in_stock is None:
        oos = bool(re.search(r"coming soon|out of stock|notify me|sold out|currently unavailable", seg, re.I))
        add = bool(re.search(r"add to cart|\bADD\b", seg))
        in_stock = False if oos else (True if add else None)

    price = ld_price
    if not price:
        m_price = re.search(r"₹\s?\d[\d,]*", seg)
        price = m_price.group(0) if m_price else ""

    if not name:
        slug = re.search(r"/prn/([^/]+)/", url or "")
        name = slug.group(1).replace("-", " ").title() if slug else url

    return {"name": name, "in_stock": in_stock, "price": price}


class Checker:
    def __init__(self, cfg, headless=True, dump=False):
        self.cfg = cfg
        self.headless = headless
        self.dump = dump
        self.terms = [t.lower() for t in cfg.get("must_contain", ["hot wheels", "hotwheels"])]
        self.http_client = str(cfg.get("http_client") or "auto").lower()
        self.timeout = int(cfg.get("request_timeout_seconds") or 25)
        self.pw = self.browser = None
        self.use_http_fallback = self.http_client in ("http", "requests", "curl")

    def _http_headers(self, lat, lon):
        headers = {
            "User-Agent": (
                "Mozilla/5.0 (Linux; Android 13; Mobile) "
                "AppleWebKit/537.36 (KHTML, like Gecko) "
                "Chrome/131.0.0.0 Mobile Safari/537.36"
            ),
            "Accept": "text/html,application/xhtml+xml,application/xml;q=0.9,*/*;q=0.8",
            "Accept-Language": "en-IN,en;q=0.9",
            "Connection": "close",
            "lat": str(lat),
            "lon": str(lon),
        }
        custom = self.cfg.get("custom_headers") or {}
        if isinstance(custom, dict):
            headers.update({str(k): str(v) for k, v in custom.items()})
        raw_cookie = str(self.cfg.get("raw_cookie") or "").strip()
        cookie_parts = [f"gr_1_lat={lat}", f"gr_1_lon={lon}", "gr_1_locality=1"]
        if raw_cookie:
            cookie_parts.append(raw_cookie)
        headers["Cookie"] = "; ".join(cookie_parts)
        return headers

    def _fetch_http(self, url, lat, lon):
        headers = self._http_headers(lat, lon)
        last_err = None

        for attempt in (1, 2, 3):
            try:
                with requests.Session() as sess:
                    r = sess.get(url, headers=headers, timeout=self.timeout, allow_redirects=True)
                if r.status_code in BLOCK_STATUSES:
                    raise RateLimitError(f"HTTP {r.status_code} on {url[:100]}")
                r.raise_for_status()
                return r.text
            except RateLimitError:
                raise
            except Exception as e:
                last_err = e
                time.sleep(1.5 * attempt)

        try:
            res = subprocess.run(
                [
                    "curl", "-sS", "-L", "--http1.1", "--tlsv1.2",
                    "--retry", "1", "--retry-delay", "1",
                    "--max-time", str(self.timeout),
                    "-w", "\n%{http_code}",
                    "-H", f"User-Agent: {headers['User-Agent']}",
                    "-H", f"Cookie: {headers['Cookie']}",
                    "-H", "Connection: close",
                    "-H", f"lat: {lat}",
                    "-H", f"lon: {lon}",
                    url,
                ],
                capture_output=True,
                text=True,
                check=True,
            )
            out = res.stdout or ""
            code_str, _, body = out.rpartition("\n")
            status = int(code_str.strip()) if code_str.strip().isdigit() else 200
            if status in BLOCK_STATUSES:
                raise RateLimitError(f"HTTP {status} via curl on {url[:100]}")
            return body
        except RateLimitError:
            raise
        except Exception as curl_err:
            raise RuntimeError(f"HTTP fetch failed ({last_err}; curl: {curl_err})") from last_err

    async def start(self):
        if self.use_http_fallback:
            log.info("Using HTTP/curl fallback mode (http_client=%s).", self.http_client)
            return
        if async_playwright is None:
            self.use_http_fallback = True
            log.warning("Playwright not importable; using HTTP/curl fallback.")
            return
        try:
            self.pw = await async_playwright().start()
            self.browser = await self.pw.chromium.launch(
                headless=self.headless,
                args=["--disable-blink-features=AutomationControlled"],
            )
        except Exception as exc:
            self.use_http_fallback = True
            log.warning("Playwright unavailable (%s); using HTTP/curl fallback.", exc)
            await self.stop()

    async def stop(self):
        if self.browser:
            try:
                await self.browser.close()
            except Exception:
                pass
            self.browser = None
        if self.pw:
            try:
                await self.pw.stop()
            except Exception:
                pass
            self.pw = None

    def _watch_urls(self):
        seen = set()
        urls = []
        for raw in (self.cfg.get("watch_urls") or []):
            u = normalize_url(str(raw))
            if not u:
                continue
            prid = extract_prid(u)
            key = f"prid:{prid}" if prid else u.lower()
            if key not in seen:
                seen.add(key)
                urls.append((key, u))
        return urls

    async def _check_address_http(self, addr):
        lat, lon = str(addr["lat"]), str(addr["lon"])
        products = {}
        loop = asyncio.get_running_loop()
        for key, url in self._watch_urls():
            html = await loop.run_in_executor(None, self._fetch_http, url, lat, lon)
            marker = check_block_text(html, has_products=False)
            if marker:
                raise RateLimitError(f"Blocked on watch link ({marker})")
            info = parse_html_product(html, url)
            products["url:" + key] = {"id": key, "watched": True, "url": url, **info}
        return products

    async def check_address(self, addr):
        if self.use_http_fallback or not self.browser:
            return await self._check_address_http(addr)

        lat, lon = str(addr["lat"]), str(addr["lon"])
        ctx = await self.browser.new_context(
            user_agent=("Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 "
                        "(KHTML, like Gecko) Chrome/131.0.0.0 Safari/537.36"),
            locale="en-IN",
            timezone_id="Asia/Kolkata",
            geolocation={"latitude": float(lat), "longitude": float(lon)},
            permissions=["geolocation"],
            viewport={"width": 1366, "height": 900},
        )
        await ctx.add_cookies([
            {"name": "gr_1_lat", "value": lat, "domain": "blinkit.com", "path": "/"},
            {"name": "gr_1_lon", "value": lon, "domain": "blinkit.com", "path": "/"},
            {"name": "gr_1_locality", "value": "1", "domain": "blinkit.com", "path": "/"},
        ])
        await ctx.add_init_script(
            "Object.defineProperty(navigator,'webdriver',{get:()=>undefined});"
            f"try{{localStorage.setItem('location', JSON.stringify({{coords:{{lat:{lat},lon:{lon},isDefault:false}}}}));}}catch(e){{}}"
        )

        async def add_loc_headers(route):
            h = dict(route.request.headers)
            h["lat"], h["lon"] = lat, lon
            await route.continue_(headers=h)

        await ctx.route(re.compile(r"blinkit\.com/v\d+/"), add_loc_headers)

        products = {}
        raw = []
        block_hits = []
        page = await ctx.new_page()

        async def on_response(resp):
            url = resp.url
            if "blinkit.com" not in url:
                return
            is_api = bool(re.search(r"/v\d+/", url))
            is_doc = resp.request.resource_type == "document"
            if resp.status in BLOCK_STATUSES and (is_api or is_doc):
                block_hits.append((resp.status, url[:120]))
            if not is_api:
                return
            if "json" not in (resp.headers.get("content-type") or ""):
                return
            try:
                data = await resp.json()
            except Exception:
                return
            raw.append({"url": url, "data": data})
            extract_products(data, self.terms, products)

        page.on("response", lambda r: asyncio.ensure_future(on_response(r)))

        try:
            for q in self.cfg.get("search_queries", ["hot wheels"]):
                resp = await page.goto(f"{BLINKIT}/s/?q={quote(q)}", wait_until="domcontentloaded", timeout=45000)
                if resp and resp.status in BLOCK_STATUSES:
                    raise RateLimitError(f"HTTP {resp.status} on search page")
                await page.wait_for_timeout(3500)
                last_h, same = 0, 0
                for _ in range(15):
                    await page.mouse.wheel(0, 3000)
                    await page.wait_for_timeout(1200)
                    h = await page.evaluate("document.body.scrollHeight")
                    same = same + 1 if h == last_h else 0
                    if same >= 2:
                        break
                    last_h = h

            dom = await page.evaluate(DOM_SCRAPE_JS, self.terms)
            for item in dom:
                key = "dom:" + item["name"].lower()
                if not any(p["name"].lower() == item["name"].lower() for p in products.values()):
                    products[key] = {"id": key, **item}
                else:
                    for p in products.values():
                        if p["name"].lower() == item["name"].lower() and p["in_stock"] is None:
                            p["in_stock"] = item["in_stock"]

            for key, url in self._watch_urls():
                resp = await page.goto(url, wait_until="domcontentloaded", timeout=45000)
                if resp and resp.status in BLOCK_STATUSES:
                    raise RateLimitError(f"HTTP {resp.status} on watch link")
                await page.wait_for_timeout(3000)
                info = await page.evaluate(PRODUCT_PAGE_JS)
                body = (await page.inner_text("body"))[:2500]
                marker = check_block_text(body, has_products=bool(info["name"]))
                if marker:
                    raise RateLimitError(f"Blocked on watch link ({marker})")
                if not info["name"]:
                    slug = re.search(r"/prn/([^/]+)/", url)
                    info["name"] = slug.group(1).replace("-", " ").title() if slug else url
                products["url:" + key] = {"id": key, "watched": True, "url": url, **info}

            text = (await page.inner_text("body"))[:2500]
            marker = check_block_text(text, has_products=bool(products))
            if marker:
                raise RateLimitError(f"Blocked by Blinkit ({marker})")
            if any(status == 429 for status, _ in block_hits):
                hit = next((s, u) for s, u in block_hits if s == 429)
                raise RateLimitError(f"HTTP {hit[0]} on {hit[1]}")
            if block_hits and not products:
                s, u = block_hits[0]
                raise RateLimitError(f"HTTP {s} on {u}")
            if "not serviceable" in text.lower() or "currently unavailable in your area" in text.lower():
                log.warning("[%s] Blinkit says this location may not be serviceable right now", addr["name"])
        finally:
            if self.dump:
                DUMP_DIR.mkdir(exist_ok=True)
                stamp = time.strftime("%Y%m%d-%H%M%S")
                safe = re.sub(r"\W+", "_", addr["name"])
                (DUMP_DIR / f"{stamp}_{safe}.json").write_text(json.dumps(raw, indent=1)[:20_000_000], encoding="utf-8")
                await page.screenshot(path=str(DUMP_DIR / f"{stamp}_{safe}.png"), full_page=True)
            await ctx.close()
        return products


def send_alerts(cfg, title, lines, call=True):
    a = cfg.get("alerts", {})
    body = title + "\n" + "\n".join(lines)
    ok_any = False

    tg = a.get("telegram", {})
    if tg.get("enabled"):
        url = f"https://api.telegram.org/bot{tg['bot_token']}/sendMessage"
        data = {"chat_id": tg["chat_id"], "text": body, "disable_web_page_preview": "true"}
        for attempt in (1, 2, 3):
            try:
                r = requests.post(url, data=data, timeout=(10, 60))
                r.raise_for_status()
                ok_any = True
                log.info("Telegram alert sent")
                break
            except requests.exceptions.ReadTimeout:
                ok_any = True
                log.warning("Telegram was slow to reply; message most likely delivered")
                break
            except Exception as e:
                log.error("Telegram failed (try %d/3): %s", attempt, e)
                time.sleep(5)

    tw = a.get("twilio", {})
    if tw.get("enabled"):
        auth = (tw["account_sid"], tw["auth_token"])
        base = f"https://api.twilio.com/2010-04-01/Accounts/{tw['account_sid']}"
        if tw.get("whatsapp"):
            try:
                r = requests.post(f"{base}/Messages.json", auth=auth, timeout=15, data={
                    "From": tw["whatsapp_from"],
                    "To": "whatsapp:" + tw["your_number"],
                    "Body": body[:1500],
                })
                r.raise_for_status()
                ok_any = True
                log.info("Twilio WhatsApp sent")
            except Exception as e:
                log.error("Twilio WhatsApp failed: %s %s", e, getattr(e, "response", None) and e.response.text)
        if tw.get("call") and call:
            try:
                say = title.replace("&", "and")
                twiml = (f'<Response><Say voice="alice" language="en-IN">{say}. '
                         f'Open Blinkit now.</Say><Pause length="1"/>'
                         f'<Say voice="alice" language="en-IN">{say}. Open Blinkit now.</Say></Response>')
                r = requests.post(f"{base}/Calls.json", auth=auth, timeout=15, data={
                    "From": tw["call_from"], "To": tw["your_number"], "Twiml": twiml,
                })
                r.raise_for_status()
                ok_any = True
                log.info("Twilio call placed")
            except Exception as e:
                log.error("Twilio call failed: %s %s", e, getattr(e, "response", None) and e.response.text)

    cmb = a.get("callmebot", {})
    if cmb.get("enabled"):
        try:
            r = requests.get("https://api.callmebot.com/whatsapp.php", timeout=20, params={
                "phone": cmb["phone"], "text": body[:1000], "apikey": cmb["apikey"],
            })
            r.raise_for_status()
            ok_any = True
            log.info("CallMeBot WhatsApp sent")
        except Exception as e:
            log.error("CallMeBot failed: %s", e)

    if not ok_any:
        log.warning("No alert channel succeeded (are any enabled in config.yaml?)")
    return ok_any


def fmt(p):
    s = {True: "IN STOCK", False: "out of stock", None: "stock unknown"}[p["in_stock"]]
    return f"{p['name']}  {p.get('price', '')}  [{s}]"


def clean_products(cfg, prods):
    cleaned = {}
    for idx, p in enumerate(prods.values()):
        raw_name = (p.get("name") or "").strip()
        low = raw_name.lower()
        if low.startswith(("showing results", "results for", "search results")):
            continue
        key = low if raw_name else f"item_{idx}"
        if key in cleaned:
            key = f"{key}#{idx}"
        cleaned[key] = p
    only = [w.lower() for w in cfg.get("only_if_name_has") or []]
    if only:
        cleaned = {k: p for k, p in cleaned.items()
                   if p.get("watched") or any(w in k.replace("-", " ") for w in only)}
    return cleaned


def decide_alerts(cfg, state, name, prods, in_stock_now, now):
    gone = float(cfg.get("gone_minutes", 180)) * 60
    warmup = float(cfg.get("warmup_minutes", 0)) * 60
    min_oos = float(cfg.get("min_out_of_stock_minutes", 0)) * 60
    dip_ratio = float(cfg.get("store_dip_ratio", 0.6))
    s = state.get(name)
    if not isinstance(s, dict) or "cars" not in s:
        s = state[name] = {"cars": {}}
    cars = s["cars"]
    last = s.get("last_check")
    if warmup > 0 and (last is None or now - last > 20 * 60):
        s["warm_until"] = now + warmup
        log.info("[%s] learning what's normally in stock for %d min, no alerts until then",
                 name, warmup // 60)
    warming = warmup > 0 and now < s.get("warm_until", 0)
    s["last_check"] = now

    n_in = len(in_stock_now)
    hours = {int(h): n for h, n in (s.get("hourly") or {}).items() if now - int(h) * 3600 < 86400}
    baseline = max(hours.values(), default=0)
    dipping = baseline >= 5 and n_in < dip_ratio * baseline
    if dipping:
        if not s.get("in_dip"):
            s["in_dip"] = True
            s["pre_dip"] = s.get("last_in_stock", [])
            log.warning("[%s] store looks closed/partial: %d in stock vs usual %d - "
                        "won't treat its return as a restock", name, n_in, baseline)
    else:
        hb = int(now // 3600)
        hours[hb] = max(hours.get(hb, 0), n_in)
        if s.get("in_dip"):
            s["in_dip"] = False
            s["dip_ended"] = now
            log.info("[%s] store back to normal (%d in stock)", name, n_in)
        s["last_in_stock"] = sorted(in_stock_now.keys())
    s["hourly"] = {str(h): n for h, n in hours.items()}
    s.pop("recent", None)
    pre_dip = set(s.get("pre_dip", [])) if (s.get("in_dip") or
                                             now - s.get("dip_ended", 0) < 1800) else set()
    if not pre_dip:
        s.pop("pre_dip", None)

    mass_return = sum(1 for k in in_stock_now
                      if cars.get(k) and not (cars[k].get("oos_at") and cars[k]["oos_at"] > cars[k].get("in_stock_at", 0))
                      and cars[k].get("in_stock_at") and now - cars[k]["in_stock_at"] > gone) >= 5
    if mass_return:
        log.info("[%s] many cars reappeared at once - store/page restored, not alerting those", name)

    out = []
    for k, p in prods.items():
        rec = cars.get(k)
        nm = p["name"]
        if k in in_stock_now:
            why, note = None, ""
            was_oos = rec and rec.get("oos_at") and rec["oos_at"] > rec.get("in_stock_at", 0)
            if rec is None:
                why, note = "new arrival", "STOCK-NEW"
            elif was_oos:
                mins = (now - rec["oos_at"]) / 60
                note = f"STOCK-BACK after {mins:.0f} min out of stock"
                if now - rec["oos_at"] >= min_oos:
                    why = "back in stock"
                else:
                    note += f" -> no alert (shorter than {min_oos / 60:.0f} min, treated as a flicker)"
            elif rec.get("in_stock_at") and now - rec["in_stock_at"] > 120:
                mins = (now - rec["in_stock_at"]) / 60
                note = f"STOCK-BACK after missing from the page for {mins:.0f} min"
                if now - rec["in_stock_at"] > gone and not mass_return:
                    why = "back in stock"
                elif mass_return:
                    note += " -> no alert (many cars reappeared at once: store/page restored)"
                else:
                    note += f" -> no alert (missing less than {gone / 60:.0f} min, treated as a page glitch)"
            if why == "back in stock" and k in pre_dip:
                why, note = None, note + " -> no alert (store reopening after a closure)"
            if why and warming:
                why, note = None, note + " -> no alert (still learning after start)"
            if why == "back in stock" and dipping:
                why, note = None, note + " -> no alert (store looks closed right now)"
            if why:
                out.append((p, why))
                note += " -> ALERT SENT"
            if note:
                log.info("[%s] %s: %s", name, note, nm)
            first = rec.get("first_seen", now) if rec else now
            cars[k] = {"name": nm, "in_stock_at": now, "oos_at": None, "first_seen": first}
        elif p["in_stock"] is False:
            rec = cars.setdefault(k, {"name": nm, "in_stock_at": 0, "oos_at": None,
                                      "first_seen": now})
            if not rec.get("oos_at") or rec.get("in_stock_at", 0) > rec["oos_at"]:
                rec["oos_at"] = now
                if rec.get("in_stock_at"):
                    log.info("[%s] STOCK-OUT (was in stock, now out of stock / coming soon): %s",
                             name, nm)
    return out


async def watch_address(cfg, checker, state, addr, once, settings, start_delay):
    name = addr["name"]
    failures = 0
    if not once and start_delay:
        await asyncio.sleep(start_delay)
    while True:
        if not once:
            wait_cd = settings.cooldown_until - time.time()
            if wait_cd > 0:
                await asyncio.sleep(wait_cd)
        t0 = time.time()
        try:
            prods = clean_products(cfg, await checker.check_address(addr))
            failures = 0
            if prods:
                settings.rate_limit_alerted = False
        except RateLimitError as e:
            failures += 1
            log.error("[%s] rate limit / block error: %s", name, e)
            await handle_rate_limit(cfg, settings, name, str(e), once=once)
            if once:
                return
            continue
        except Exception as e:
            failures += 1
            log.error("[%s] check failed: %s", name, e)
            send_alerts(
                cfg,
                f"Blinkit Bot Fetch Error at {name} (#{failures})",
                [
                    f"Interval: {format_interval(settings.interval)}",
                    f"Error: {str(e)[:400]}",
                ],
                call=False,
            )
            if once:
                return
            await asyncio.sleep(min(settings.interval, MIN_INTERVAL_SECONDS) + random.uniform(0, settings.jitter))
            continue

        in_stock_now = {k: p for k, p in prods.items()
                        if p["in_stock"] is True or (p["in_stock"] is None and not p.get("watched"))}
        log.info("[%s] %d Hot Wheels listed, %d in stock (%.1fs)",
                 name, len(prods), len(in_stock_now), time.time() - t0)
        if once:
            print("\n".join([f"== {name} =="] + [f"   {fmt(p)}" for p in
                             sorted(prods.values(), key=lambda x: x["name"])]))

        if not prods:
            log.warning("[%s] got 0 results, ignoring this check", name)
        else:
            new = decide_alerts(cfg, state, name, prods, in_stock_now, time.time())
            if new and not once:
                lines = [f"- {p['name']} {p.get('price', '')} ({why})"
                         + (f"\n  {p['url']}" if p.get("url") else "")
                         for p, why in new][:15]
                title = f"Hot Wheels in stock on Blinkit at {name}! {len(new)} new"
                log.info("ALERT: %s\n%s", title, "\n".join(lines))
                send_alerts(cfg, title, lines + [BLINKIT + "/s/?q=hot%20wheels"])
            save_state(state)
        if once:
            return
        await asyncio.sleep(max(0, settings.interval - (time.time() - t0)) + random.uniform(0, settings.jitter))


async def run(cfg, once=False, headless=True, dump=False):
    checker = Checker(cfg, headless=headless, dump=dump)
    await checker.start()
    state = load_state()
    interval = max(MIN_INTERVAL_SECONDS, int(cfg.get("poll_interval_seconds", DEFAULT_INTERVAL_SECONDS)))
    raw_jitter = cfg.get("jitter_seconds")
    jitter = int(raw_jitter) if raw_jitter is not None else calc_jitter(interval)
    settings = RuntimeSettings(interval, jitter)
    addrs = cfg["addresses"]
    log.info("Check interval: %s (+0..%ds jitter)", format_interval(settings.interval), settings.jitter)
    try:
        await asyncio.gather(*[
            watch_address(cfg, checker, state, a, once, settings, i * settings.interval / len(addrs))
            for i, a in enumerate(addrs)])
    finally:
        settings.stop_event.set()
        await checker.stop()


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--once", action="store_true")
    ap.add_argument("--dump", action="store_true")
    ap.add_argument("--show", action="store_true")
    ap.add_argument("--test-alert", action="store_true")
    ap.add_argument("--interval", type=int)
    ap.add_argument("--set-interval", action="store_true")
    args = ap.parse_args()
    logging.basicConfig(level=logging.INFO, format="%(asctime)s %(message)s", datefmt="%H:%M:%S",
                        handlers=[logging.StreamHandler(), logging.FileHandler(HERE / "bot.log")])
    cfg = load_config()
    if args.interval is not None:
        if args.interval < MIN_INTERVAL_SECONDS:
            sys.exit(f"Minimum allowed interval is {MIN_INTERVAL_SECONDS} seconds.")
        saved_i, saved_j = update_config_interval(cfg, args.interval)
        log.info("Saved interval: %s (+0..%ds jitter)", format_interval(saved_i), saved_j)
        if not (args.once or args.test_alert or args.set_interval):
            asyncio.run(run(cfg, once=False, headless=not args.show, dump=args.dump))
            return
    if args.set_interval:
        cur = max(MIN_INTERVAL_SECONDS, int(cfg.get("poll_interval_seconds", DEFAULT_INTERVAL_SECONDS)))
        _prompt_interval_sync(cfg, cur, wait_seconds=None, stop_event=threading.Event(), is_rate_limit=False)
        return
    if args.test_alert:
        cur = max(MIN_INTERVAL_SECONDS, int(cfg.get("poll_interval_seconds", DEFAULT_INTERVAL_SECONDS)))
        send_alerts(cfg, "Test alert from your Hot Wheels bot",
                    [f"If you got this, alerts work. Interval: {format_interval(cur)}"])
        return
    asyncio.run(run(cfg, once=args.once, headless=not args.show, dump=args.dump))


if __name__ == "__main__":
    main()
