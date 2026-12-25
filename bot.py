#!/usr/bin/env python3
"""
Blinkit Hot Wheels stock alert bot - Termux / Mobile Edition.

Lightweight version built for Android Termux (no Chromium/Playwright required
by default). Checks Blinkit every 3 minutes (180s, configurable) at your delivery
addresses and notifies you on Telegram and/or Termux:API local notification
whenever a car newly arrives or comes back in stock.

Optional fallback:
  If Blinkit blocks lightweight HTTP requests on your network (403/Cloudflare),
  you can pass browser cookies/headers in config.yaml, install curl_cffi, OR run
  with --playwright inside proot-distro Ubuntu (if Playwright is installed).

Usage:
  python bot.py                 # run forever (every 3 min by default)
  python bot.py --once          # one check of every address, print results, exit
  python bot.py --once --dump   # same + save raw Blinkit responses to ./dumps
  python bot.py --test-alert    # send a test notification on enabled channels
  python bot.py --interval 180  # override poll interval in seconds
  python bot.py --playwright    # use Playwright browser mode (proot-distro only)
"""
import argparse
import asyncio
import json
import logging
from logging.handlers import RotatingFileHandler
import os
import random
import re
import shutil
import signal
import subprocess
import sys
import tempfile
import time
from pathlib import Path
from urllib.parse import quote

import requests
import yaml

try:
    from bs4 import BeautifulSoup
except ImportError:
    BeautifulSoup = None

try:
    from curl_cffi import requests as cffi_requests
except ImportError:
    cffi_requests = None

HERE = Path(__file__).resolve().parent
STATE_FILE = HERE / "state.json"
DUMP_DIR = HERE / "dumps"
BLINKIT = "https://blinkit.com"

DEFAULT_UA = (
    "Mozilla/5.0 (Linux; Android 14; Pixel 8) AppleWebKit/537.36 "
    "(KHTML, like Gecko) Chrome/131.0.0.0 Mobile Safari/537.36"
)
DESKTOP_UA = (
    "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 "
    "(KHTML, like Gecko) Chrome/131.0.0.0 Safari/537.36"
)

log = logging.getLogger("hotwheels")
STOP_REQUESTED = False


def _handle_stop(signum, frame):
    global STOP_REQUESTED
    STOP_REQUESTED = True
    log.info("Stop signal received (%s). Exiting cleanly...", signum)


# --------------------------------------------------------------------------
# Config / state
# --------------------------------------------------------------------------
def load_config():
    path = HERE / "config.yaml"
    if not path.exists():
        sys.exit(
            "config.yaml not found. Copy config.example.yaml to config.yaml and fill it in:\n"
            "  cp config.example.yaml config.yaml"
        )
    cfg = yaml.safe_load(path.read_text(encoding="utf-8")) or {}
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
    enabled_channels = [
        c for c in ("telegram", "termux", "twilio", "callmebot")
        if (al.get(c) or {}).get("enabled")
    ]
    if not enabled_channels:
        problems.append(
            "turn on at least one alert channel under 'alerts:' (telegram or termux)"
        )

    tg = al.get("telegram") or {}
    if tg.get("enabled") and (
        not tg.get("bot_token") or "PASTE" in str(tg.get("bot_token"))
        or not tg.get("chat_id") or "PASTE" in str(tg.get("chat_id"))
    ):
        problems.append("Telegram is enabled but bot_token / chat_id are not filled in")

    if problems:
        sys.exit("config.yaml needs fixing:\n  - " + "\n  - ".join(problems))
    return cfg


def load_state():
    if STATE_FILE.exists():
        try:
            return json.loads(STATE_FILE.read_text(encoding="utf-8"))
        except Exception as e:
            log.warning("Could not read state.json (%s); starting fresh", e)
    return {}


def save_state(state):
    """Atomic write so state.json never corrupts if Android kills Termux."""
    data = json.dumps(state, indent=2, ensure_ascii=False)
    fd, tmp_path = tempfile.mkstemp(prefix=".state_", suffix=".tmp", dir=str(STATE_FILE.parent))
    try:
        with os.fdopen(fd, "w", encoding="utf-8") as f:
            f.write(data)
            f.flush()
            os.fsync(f.fileno())
        os.replace(tmp_path, STATE_FILE)
    except Exception:
        try:
            os.unlink(tmp_path)
        except OSError:
            pass
        raise


# --------------------------------------------------------------------------
# Product extraction (JSON + embedded HTML + rendered DOM fallback)
# --------------------------------------------------------------------------
NAME_KEYS = ("name", "display_name", "product_name", "title")
ID_KEYS = ("product_id", "prid", "identity", "id", "pid")


def _text(v):
    """Blinkit often wraps strings as {'text': '...'}."""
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
            return str(v).strip()
        if isinstance(v, dict):
            inner = v.get("id") or v.get("product_id")
            if inner:
                return str(inner).strip()
    return None


def _in_stock(d):
    """Return True/False if dict explicitly indicates stock, else None."""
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
    v = d.get("product_state") or d.get("state") or d.get("stock_status") or d.get("availability")
    if isinstance(v, str):
        vl = v.lower()
        if "out" in vl or "sold" in vl or "unavailable" in vl or "coming" in vl or "outofstock" in vl:
            return False
        if "avail" in vl or "in_stock" in vl or "instock" in vl:
            return True
    return None


def _deep_in_stock(obj, depth=0):
    stock = _in_stock(obj)
    if stock is not None or depth >= 3:
        return stock
    for v in obj.values():
        if isinstance(v, dict):
            stock = _deep_in_stock(v, depth + 1)
            if stock is not None:
                return stock
    return None


def _price(d):
    for k in ("price", "normal_price", "offer_price", "selling_price", "mrp"):
        val = d.get(k)
        if isinstance(val, (int, float)) and not isinstance(val, bool):
            p = f"₹{int(val) if float(val).is_integer() else val}"
            return p
        t = _text(val)
        if t:
            t = t.strip()
            if re.fullmatch(r"\d+(\.\d+)?", t):
                return f"₹{t}"
            return t
    offers = d.get("offers")
    if isinstance(offers, dict) and offers.get("price") is not None:
        return f"₹{offers['price']}"
    return ""


def _product_url(d, pid):
    for k in ("deeplink", "url", "product_url", "canonical_url"):
        v = d.get(k)
        if isinstance(v, str) and v.startswith("http"):
            return v
        if isinstance(v, str) and v.startswith("/prn/"):
            return BLINKIT + v
    if pid and pid.isdigit() and len(pid) >= 4:
        return f"{BLINKIT}/prn/product/prid/{pid}"
    return ""


def extract_products(obj, terms, out):
    """Walk any JSON tree and collect Hot Wheels product dicts."""
    if isinstance(obj, dict):
        name = None
        for k in NAME_KEYS:
            name = _text(obj.get(k))
            if name:
                break
        pid = _ident(obj)
        if name and pid and any(t in name.lower() for t in terms):
            stock = _deep_in_stock(obj)
            prev = out.get(pid)
            price = _price(obj)
            if prev is None or (prev["in_stock"] is None and stock is not None):
                rec = {
                    "id": pid,
                    "name": name.strip(),
                    "in_stock": stock,
                    "price": price or (prev.get("price", "") if prev else ""),
                }
                url = _product_url(obj, pid)
                if url:
                    rec["url"] = url
                out[pid] = rec
            elif prev and not prev.get("price") and price:
                prev["price"] = price
        for v in obj.values():
            extract_products(v, terms, out)
    elif isinstance(obj, list):
        for v in obj:
            extract_products(v, terms, out)


def extract_json_blobs_from_html(html):
    """Pull JSON payloads embedded inside <script> tags (Next.js, LD+JSON, state blobs)."""
    blobs = []
    if not html:
        return blobs

    if BeautifulSoup is not None:
        soup = BeautifulSoup(html, "html.parser")
        for script in soup.find_all("script"):
            txt = (script.string or script.get_text() or "").strip()
            if not txt:
                continue
            sid = (script.get("id") or "").lower()
            stype = (script.get("type") or "").lower()
            if sid == "__next_data__" or "json" in stype:
                try:
                    blobs.append(json.loads(txt))
                except Exception:
                    pass
                continue
            for m in re.finditer(
                r"(?:window\.__[A-Z0-9_]+__|self\.__next_f\.push)\s*=\s*(\{.*?\})\s*;?\s*$",
                txt,
                re.DOTALL,
            ):
                try:
                    blobs.append(json.loads(m.group(1)))
                except Exception:
                    pass
            # Also try __INITIAL_STATE__ style assignment anywhere in script
            if "hot wheel" in txt.lower() or "hotwheel" in txt.lower():
                m_state = re.search(r"window\.[A-Za-z0-9_]+\s*=\s*(\{.*\})\s*;?", txt, re.DOTALL)
                if m_state:
                    try:
                        blobs.append(json.loads(m_state.group(1)))
                    except Exception:
                        pass
    else:
        seen_raw = set()
        for pat in (
            r'<script[^>]+id=["\']__NEXT_DATA__["\'][^>]*>(.*?)</script>',
            r'<script[^>]+type=["\']application/(?:ld\+)?json["\'][^>]*>(.*?)</script>',
        ):
            for m in re.finditer(pat, html, re.IGNORECASE | re.DOTALL):
                raw_txt = m.group(1).strip()
                if raw_txt in seen_raw:
                    continue
                seen_raw.add(raw_txt)
                try:
                    blobs.append(json.loads(raw_txt))
                except Exception:
                    pass
    return blobs


def parse_dom_html(html, terms):
    """Pure-Python equivalent of DOM_SCRAPE_JS for HTML pages."""
    if not html or BeautifulSoup is None:
        return []
    soup = BeautifulSoup(html, "html.parser")
    res = []
    seen = set()
    for tag in soup.find_all(["div", "a", "span", "h2", "h3", "h4"]):
        direct = " ".join(
            str(c).strip() for c in tag.contents if isinstance(c, str) and str(c).strip()
        ).strip()
        if not direct or len(direct) > 300:
            continue
        low = direct.lower()
        if not any(t in low for t in terms):
            continue
        card = tag
        found_card = None
        for _ in range(8):
            if card is None or card.name in ("body", "html", "[document]"):
                break
            ct = card.get_text(" ", strip=True)
            if (
                re.search(r"\bADD\b", ct)
                or re.search(r"out of stock|coming soon|sold out|notify", ct, re.I)
            ):
                found_card = card
                break
            card = card.parent
        if found_card is None:
            continue
        ct = found_card.get_text(" ", strip=True)
        name_line = next(
            (ln.strip() for ln in direct.splitlines() if any(t in ln.lower() for t in terms)),
            direct,
        )
        norm = name_line.lower()
        if norm in seen:
            continue
        seen.add(norm)
        oos = bool(re.search(r"out of stock|notify me|sold out|coming soon", ct, re.I))
        add = bool(re.search(r"\bADD\b", ct))
        pm = re.search(r"₹\s?\d[\d,]*", ct)
        href = ""
        link = found_card if found_card.name == "a" else found_card.find("a", href=re.compile(r"/prn/"))
        if link and link.get("href"):
            href = link["href"] if link["href"].startswith("http") else BLINKIT + link["href"]
        item = {
            "name": name_line,
            "in_stock": False if oos else (True if add else None),
            "price": pm.group(0) if pm else "",
        }
        if href:
            item["url"] = href
        res.append(item)
    return res


def parse_product_page_html(html):
    """Pure-Python equivalent of PRODUCT_PAGE_JS."""
    if not html:
        return {"name": "", "in_stock": None, "price": ""}
    if BeautifulSoup is not None:
        soup = BeautifulSoup(html, "html.parser")
        h1 = soup.find("h1")
        name = h1.get_text(" ", strip=True) if h1 else ""
        body = soup.get_text("\n", strip=True)
    else:
        hm = re.search(r"<h1[^>]*>(.*?)</h1>", html, re.I | re.S)
        name = re.sub(r"<[^>]+>", " ", hm.group(1)).strip() if hm else ""
        body = re.sub(r"<[^>]+>", " ", html)
    start = body.find(name) if name else 0
    if start < 0:
        start = 0
    end = body.lower().find("why shop from blinkit", start)
    if end < 0:
        end = start + 800
    seg = body[start:end]
    oos = bool(re.search(r"coming soon|out of stock|notify me|sold out|currently unavailable", seg, re.I))
    add = bool(re.search(r"add to cart|\bADD\b", seg, re.I))
    pm = re.search(r"₹\s?\d[\d,]*", seg)
    return {
        "name": name,
        "in_stock": False if oos else (True if add else None),
        "price": pm.group(0) if pm else "",
    }


def is_blocked_response(status_code, text):
    if status_code in (403, 429, 503):
        low = (text or "")[:3000].lower()
        if status_code == 403 or "cloudflare" in low or "access denied" in low or "just a moment" in low or "blocked" in low:
            return True
    low = (text or "")[:3000].lower()
    if any(
        marker in low
        for marker in (
            "access denied",
            "you have been blocked",
            "cf-browser-verification",
            "enable javascript and cookies to continue",
            "just a moment...",
        )
    ):
        return True
    return False


# --------------------------------------------------------------------------
# Lightweight Mobile HTTP Checker (Termux default)
# --------------------------------------------------------------------------
class HttpChecker:
    def __init__(self, cfg, dump=False):
        self.cfg = cfg
        self.dump = dump
        self.terms = [t.lower() for t in cfg.get("must_contain", ["hot wheels", "hotwheels"])]
        self.mode = str(cfg.get("http_client", "auto")).lower()
        self.timeout = int(cfg.get("request_timeout_seconds", 25))
        self.custom_headers = cfg.get("custom_headers") or {}
        self.raw_cookie = str(cfg.get("raw_cookie") or "").strip()
        self.api_urls = cfg.get("search_api_urls") or [
            f"{BLINKIT}/v1/layout/search?q={{q}}&search_type=type_to_search",
            f"{BLINKIT}/v6/search/products?q={{q}}&start=0&size=40",
        ]
        self.curl_bin = shutil.which("curl")
        self.has_cffi = cffi_requests is not None
        self.session = None
        if self.mode in ("auto", "curl_cffi") and self.has_cffi:
            self.session_kind = "curl_cffi"
            self.session = cffi_requests.Session(impersonate="chrome")
        elif self.mode == "curl" and self.curl_bin:
            self.session_kind = "curl"
        else:
            self.session_kind = "requests"
            self.session = requests.Session()
        log.info("HTTP client ready: %s (curl_cffi=%s, curl=%s, bs4=%s)",
                 self.session_kind, self.has_cffi, bool(self.curl_bin), BeautifulSoup is not None)

    def _build_headers(self, lat, lon, accept_json=False):
        headers = {
            "User-Agent": str(self.cfg.get("user_agent") or DEFAULT_UA),
            "Accept": (
                "application/json, text/plain, */*"
                if accept_json
                else "text/html,application/xhtml+xml,application/xml;q=0.9,*/*;q=0.8"
            ),
            "Accept-Language": "en-IN,en;q=0.9,hi;q=0.8",
            "Referer": f"{BLINKIT}/",
            "lat": lat,
            "lon": lon,
            "app_client": "consumer_web",
        }
        cookie_parts = [f"gr_1_lat={lat}", f"gr_1_lon={lon}", "gr_1_locality=1"]
        if self.raw_cookie:
            cookie_parts.append(self.raw_cookie)
        headers["Cookie"] = "; ".join(cookie_parts)
        for k, v in self.custom_headers.items():
            if v is not None and str(v).strip():
                headers[str(k)] = str(v)
        return headers

    def _fetch_curl_cli(self, url, headers, method="GET", json_body=None):
        cmd = [
            self.curl_bin, "-sS", "-L", "--max-time", str(self.timeout),
            "-w", "\n__HTTP_CODE__:%{http_code}",
            "-X", method,
        ]
        for k, v in headers.items():
            cmd.extend(["-H", f"{k}: {v}"])
        if json_body is not None:
            cmd.extend(["-H", "Content-Type: application/json", "-d", json.dumps(json_body)])
        cmd.append(url)
        proc = subprocess.run(cmd, capture_output=True, text=True, timeout=self.timeout + 10)
        out = proc.stdout or ""
        if "__HTTP_CODE__:" in out:
            body, code_str = out.rsplit("__HTTP_CODE__:", 1)
            try:
                status = int(code_str.strip())
            except ValueError:
                status = 0
        else:
            body, status = out, 0
        return status, body

    def _fetch(self, url, lat, lon, accept_json=False, method="GET", json_body=None):
        headers = self._build_headers(lat, lon, accept_json=accept_json)

        if self.session_kind == "curl":
            return self._fetch_curl_cli(url, headers, method=method, json_body=json_body)

        try:
            if method == "POST":
                resp = self.session.post(url, headers=headers, json=json_body, timeout=self.timeout)
            else:
                resp = self.session.get(url, headers=headers, timeout=self.timeout)
            status, body = resp.status_code, resp.text
        except Exception as e:
            if self.mode == "auto" and self.curl_bin:
                log.debug("Primary client failed (%s); trying curl fallback", e)
                return self._fetch_curl_cli(url, headers, method=method, json_body=json_body)
            raise

        # If plain requests hit Cloudflare/403 in auto mode, retry once via curl CLI if present
        if (
            self.mode == "auto"
            and self.session_kind == "requests"
            and self.curl_bin
            and is_blocked_response(status, body)
        ):
            log.debug("requests blocked (%s); trying system curl fallback", status)
            status2, body2 = self._fetch_curl_cli(url, headers, method=method, json_body=json_body)
            if status2 and not is_blocked_response(status2, body2):
                return status2, body2
        return status, body

    def _merge_dom(self, dom_items, products):
        for item in dom_items:
            key = "dom:" + item["name"].lower()
            existing = next(
                (p for p in products.values() if p["name"].lower() == item["name"].lower()),
                None,
            )
            if existing is None:
                products[key] = {"id": key, **item}
            else:
                if existing["in_stock"] is None and item.get("in_stock") is not None:
                    existing["in_stock"] = item["in_stock"]
                if not existing.get("price") and item.get("price"):
                    existing["price"] = item["price"]
                if not existing.get("url") and item.get("url"):
                    existing["url"] = item["url"]

    def check_address(self, addr):
        lat, lon = str(addr["lat"]), str(addr["lon"])
        products = {}
        raw_dump = []
        blocked_hits = 0

        for q in self.cfg.get("search_queries", ["hot wheels"]):
            encoded_q = quote(q)
            # 1) Try lightweight JSON search API endpoints directly
            for tmpl in self.api_urls:
                api_url = tmpl.replace("{q}", encoded_q).replace("{lat}", lat).replace("{lon}", lon)
                methods = [("GET", None)]
                if "/layout/search" in api_url:
                    methods.append(("POST", {"q": q, "search_type": "type_to_search"}))
                for method, payload in methods:
                    try:
                        status, text = self._fetch(
                            api_url, lat, lon, accept_json=True, method=method, json_body=payload
                        )
                    except Exception as e:
                        log.debug("[%s] API %s failed: %s", addr["name"], api_url, e)
                        continue
                    raw_dump.append({
                        "url": api_url, "method": method, "status": status, "body": text[:200000]
                    })
                    if is_blocked_response(status, text):
                        blocked_hits += 1
                        continue
                    if status == 200 and text.lstrip().startswith(("{", "[")):
                        try:
                            data = json.loads(text)
                            extract_products(data, self.terms, products)
                        except Exception:
                            pass
                        break  # GET succeeded; skip POST duplicate

            # 2) Fetch search web page HTML (extract embedded JSON + DOM fallback)
            page_url = f"{BLINKIT}/s/?q={encoded_q}"
            status, html = self._fetch(page_url, lat, lon, accept_json=False)
            raw_dump.append({"url": page_url, "method": "GET", "status": status, "body": html[:250000]})
            if is_blocked_response(status, html):
                blocked_hits += 1
            elif status == 200 and html:
                for blob in extract_json_blobs_from_html(html):
                    extract_products(blob, self.terms, products)
                self._merge_dom(parse_dom_html(html, self.terms), products)
                low_html = html.lower()
                if "not serviceable" in low_html or "currently unavailable in your area" in low_html:
                    log.warning("[%s] Blinkit says this location may not be serviceable right now", addr["name"])

        # 3) Specific watched product URLs
        for url in self.cfg.get("watch_urls") or []:
            status, html = self._fetch(url, lat, lon, accept_json=False)
            raw_dump.append({"url": url, "method": "GET", "status": status, "body": html[:250000]})
            if is_blocked_response(status, html):
                blocked_hits += 1
                raise RuntimeError(
                    "Blinkit blocked this request (HTTP %s / Cloudflare challenge). "
                    "Add raw_cookie in config.yaml, install curl_cffi, or use --playwright." % status
                )
            if status == 200 and html:
                found_json = {}
                for blob in extract_json_blobs_from_html(html):
                    extract_products(blob, self.terms, found_json)
                info = parse_product_page_html(html)
                if not info["name"]:
                    if found_json:
                        first_j = next(iter(found_json.values()))
                        info["name"] = first_j.get("name", "")
                        if info["in_stock"] is None:
                            info["in_stock"] = first_j.get("in_stock")
                        if not info["price"]:
                            info["price"] = first_j.get("price", "")
                if not info["name"]:
                    slug = re.search(r"/prn/([^/]+)/", url)
                    info["name"] = slug.group(1).replace("-", " ").title() if slug else url
                key = "url:" + url
                products[key] = {"id": key, "watched": True, "url": url, **info}

        if self.dump:
            DUMP_DIR.mkdir(exist_ok=True)
            stamp = time.strftime("%Y%m%d-%H%M%S")
            safe = re.sub(r"\W+", "_", addr["name"])
            (DUMP_DIR / f"{stamp}_{safe}.json").write_text(
                json.dumps(raw_dump, indent=1, ensure_ascii=False)[:10_000_000],
                encoding="utf-8",
            )
            log.info("[%s] Saved dump to %s", addr["name"], DUMP_DIR / f"{stamp}_{safe}.json")

        if not products and blocked_hits > 0:
            raise RuntimeError(
                "Blinkit blocked HTTP request (403/Cloudflare). "
                "See README: copy browser cookie to config.yaml OR use curl_cffi / --playwright."
            )
        return products


# --------------------------------------------------------------------------
# Optional Playwright fallback (for proot-distro Ubuntu on Termux / PC)
# --------------------------------------------------------------------------
DOM_SCRAPE_JS = r"""
(terms) => {
  const res = [];
  const seen = new Set();
  const nodes = Array.from(document.querySelectorAll('div, a'));
  for (const n of nodes) {
    const own = Array.from(n.childNodes).filter(c => c.nodeType === 3).map(c => c.textContent).join(' ').trim();
    if (!own || own.length > 300) continue;
    const low = own.toLowerCase();
    if (!terms.some(x => low.includes(x))) continue;
    let card = n, hops = 0;
    while (card && hops < 8) {
      const ct = (card.innerText || '');
      if (/\bADD\b/.test(ct) || /out of stock|coming soon|notify/i.test(ct)) break;
      card = card.parentElement; hops++;
    }
    if (!card) continue;
    const ct = card.innerText || '';
    const nameLine = own.split('\n').find(l => terms.some(x => l.toLowerCase().includes(x))) || own;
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


class PlaywrightChecker:
    def __init__(self, cfg, dump=False):
        self.cfg = cfg
        self.dump = dump
        self.terms = [t.lower() for t in cfg.get("must_contain", ["hot wheels", "hotwheels"])]
        self.pw = self.browser = None

    async def start(self):
        try:
            from playwright.async_api import async_playwright
        except ImportError:
            sys.exit(
                "Playwright is not installed. Run without --playwright on Termux, "
                "or install Playwright inside proot-distro Ubuntu."
            )
        self.pw = await async_playwright().start()
        self.browser = await self.pw.chromium.launch(
            headless=True,
            args=["--disable-blink-features=AutomationControlled", "--no-sandbox"],
        )

    async def stop(self):
        if self.browser:
            await self.browser.close()
        if self.pw:
            await self.pw.stop()

    async def check_address(self, addr):
        lat, lon = str(addr["lat"]), str(addr["lon"])
        ctx = await self.browser.new_context(
            user_agent=str(self.cfg.get("user_agent") or DESKTOP_UA),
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
        page = await ctx.new_page()

        async def on_response(resp):
            url = resp.url
            if "blinkit.com" not in url or "/v" not in url:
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
                await page.goto(f"{BLINKIT}/s/?q={quote(q)}", wait_until="domcontentloaded", timeout=45000)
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
            for url in self.cfg.get("watch_urls") or []:
                await page.goto(url, wait_until="domcontentloaded", timeout=45000)
                await page.wait_for_timeout(3000)
                info = await page.evaluate(PRODUCT_PAGE_JS)
                if not info["name"]:
                    slug = re.search(r"/prn/([^/]+)/", url)
                    info["name"] = slug.group(1).replace("-", " ").title() if slug else url
                key = "url:" + url
                products[key] = {"id": key, "watched": True, "url": url, **info}
            text = (await page.inner_text("body"))[:2000].lower()
            if "access denied" in text or "you have been blocked" in text:
                raise RuntimeError("Blinkit blocked this request (access denied page).")
        finally:
            if self.dump:
                DUMP_DIR.mkdir(exist_ok=True)
                stamp = time.strftime("%Y%m%d-%H%M%S")
                safe = re.sub(r"\W+", "_", addr["name"])
                (DUMP_DIR / f"{stamp}_{safe}.json").write_text(
                    json.dumps(raw, indent=1, ensure_ascii=False)[:15_000_000],
                    encoding="utf-8",
                )
            await ctx.close()
        return products


# --------------------------------------------------------------------------
# Alerts (Telegram + Termux:API local notification + Twilio + CallMeBot)
# --------------------------------------------------------------------------
def send_alerts(cfg, title, lines, call=True):
    a = cfg.get("alerts", {})
    body = title + "\n" + "\n".join(lines)
    ok_any = False

    tg = a.get("telegram", {})
    if tg.get("enabled"):
        url = f"https://api.telegram.org/bot{tg['bot_token']}/sendMessage"
        data = {
            "chat_id": tg["chat_id"],
            "text": body[:4000],
            "disable_web_page_preview": "true",
        }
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

    tx = a.get("termux", {})
    if tx.get("enabled"):
        if shutil.which("termux-notification"):
            try:
                short_content = "\n".join(lines[:5])[:500]
                cmd = [
                    "termux-notification",
                    "--title", title[:80],
                    "--content", short_content or title,
                    "--priority", "high",
                    "--sound",
                    "--vibrate", "300,200,300",
                    "--id", str(int(time.time()) % 100000),
                ]
                subprocess.run(cmd, timeout=10, check=True)
                ok_any = True
                log.info("Termux notification sent")
            except Exception as e:
                log.error("Termux notification failed: %s", e)
        else:
            log.warning("termux-notification not found (install Termux:API app + 'pkg install termux-api')")

    tw = a.get("twilio", {})
    if tw.get("enabled"):
        auth = (tw["account_sid"], tw["auth_token"])
        base = f"https://api.twilio.com/2010-04-01/Accounts/{tw['account_sid']}"
        if tw.get("whatsapp"):
            try:
                r = requests.post(
                    f"{base}/Messages.json",
                    auth=auth,
                    timeout=15,
                    data={
                        "From": tw["whatsapp_from"],
                        "To": "whatsapp:" + tw["your_number"],
                        "Body": body[:1500],
                    },
                )
                r.raise_for_status()
                ok_any = True
                log.info("Twilio WhatsApp sent")
            except Exception as e:
                log.error("Twilio WhatsApp failed: %s", e)
        if tw.get("call") and call:
            try:
                say = title.replace("&", "and")
                twiml = (
                    f'<Response><Say voice="alice" language="en-IN">{say}. '
                    f'Open Blinkit now.</Say><Pause length="1"/>'
                    f'<Say voice="alice" language="en-IN">{say}. Open Blinkit now.</Say></Response>'
                )
                r = requests.post(
                    f"{base}/Calls.json",
                    auth=auth,
                    timeout=15,
                    data={"From": tw["call_from"], "To": tw["your_number"], "Twiml": twiml},
                )
                r.raise_for_status()
                ok_any = True
                log.info("Twilio call placed")
            except Exception as e:
                log.error("Twilio call failed: %s", e)

    cmb = a.get("callmebot", {})
    if cmb.get("enabled"):
        try:
            r = requests.get(
                "https://api.callmebot.com/whatsapp.php",
                timeout=20,
                params={"phone": cmb["phone"], "text": body[:1000], "apikey": cmb["apikey"]},
            )
            r.raise_for_status()
            ok_any = True
            log.info("CallMeBot WhatsApp sent")
        except Exception as e:
            log.error("CallMeBot failed: %s", e)

    if not ok_any:
        log.warning("No alert channel succeeded (check config.yaml)")
    return ok_any


# --------------------------------------------------------------------------
# Stock diffing & alert decision logic (calibrated for 3-min polling)
# --------------------------------------------------------------------------
def fmt(p):
    s = {True: "IN STOCK", False: "out of stock", None: "stock unknown"}[p["in_stock"]]
    return f"{p['name']}  {p.get('price', '')}  [{s}]"


def clean_products(cfg, prods):
    cleaned = {}
    for p in prods.values():
        nm = p["name"].strip().lower()
        if nm.startswith(("showing results", "results for", "search results")):
            continue
        prev = cleaned.get(nm)
        if prev is None:
            cleaned[nm] = p
        else:
            if prev.get("in_stock") is None and p.get("in_stock") is not None:
                prev["in_stock"] = p["in_stock"]
            if not prev.get("price") and p.get("price"):
                prev["price"] = p["price"]
            if not prev.get("url") and p.get("url"):
                prev["url"] = p["url"]
    only = [w.lower() for w in cfg.get("only_if_name_has") or []]
    if only:
        cleaned = {
            k: p for k, p in cleaned.items()
            if p.get("watched") or any(w in k.replace("-", " ") for w in only)
        }
    return cleaned


def decide_alerts(cfg, state, name, prods, in_stock_now, now, interval=180):
    gone = float(cfg.get("gone_minutes", 180)) * 60
    warmup = float(cfg.get("warmup_minutes", 10)) * 60
    min_oos = float(cfg.get("min_out_of_stock_minutes", 15)) * 60
    dip_ratio = float(cfg.get("store_dip_ratio", 0.6))
    # Avoid false "missing from page" logs on 3-minute polling intervals
    missing_log_gap = max(interval * 2.5, 420)
    stale_restart_gap = max(20 * 60, interval * 5)

    s = state.get(name)
    if not isinstance(s, dict) or "cars" not in s:
        s = state[name] = {"cars": {}}
    cars = s["cars"]
    last = s.get("last_check")
    if last is None or now - last > stale_restart_gap:
        s["warm_until"] = now + warmup
        log.info("[%s] learning what's normally in stock for %.0f min, no alerts until then",
                 name, warmup / 60)
    warming = now < s.get("warm_until", 0)
    s["last_check"] = now

    n_in = len(in_stock_now)
    hours = {int(h): n for h, n in (s.get("hourly") or {}).items() if now - int(h) * 3600 < 86400}
    baseline = max(hours.values(), default=0)
    dipping = baseline >= 5 and n_in < dip_ratio * baseline
    if dipping:
        if not s.get("in_dip"):
            s["in_dip"] = True
            s["pre_dip"] = s.get("last_in_stock", [])
            log.warning("[%s] store looks closed/partial: %d in stock vs usual %d",
                        name, n_in, baseline)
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

    pre_dip = set(s.get("pre_dip", [])) if (
        s.get("in_dip") or now - s.get("dip_ended", 0) < 1800
    ) else set()
    if not pre_dip:
        s.pop("pre_dip", None)

    mass_return = sum(
        1 for k in in_stock_now
        if cars.get(k)
        and not (cars[k].get("oos_at") and cars[k]["oos_at"] > cars[k].get("in_stock_at", 0))
        and cars[k].get("in_stock_at")
        and now - cars[k]["in_stock_at"] > gone
    ) >= 5
    if mass_return:
        log.info("[%s] many cars reappeared at once - store/page restored, skipping alerts", name)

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
                    note += f" -> no alert (< {min_oos / 60:.0f} min, treated as flicker)"
            elif rec.get("in_stock_at") and now - rec["in_stock_at"] > missing_log_gap:
                mins = (now - rec["in_stock_at"]) / 60
                note = f"STOCK-BACK after missing for {mins:.0f} min"
                if now - rec["in_stock_at"] > gone and not mass_return:
                    why = "back in stock"
                elif mass_return:
                    note += " -> no alert (mass return)"
                else:
                    note += f" -> no alert (< {gone / 60:.0f} min missing)"
            if why == "back in stock" and k in pre_dip:
                why, note = None, note + " -> no alert (store reopening)"
            if why and warming:
                why, note = None, note + " -> no alert (learning mode)"
            if why == "back in stock" and dipping:
                why, note = None, note + " -> no alert (store closed/partial)"
            if why:
                out.append((p, why))
                note += " -> ALERT SENT"
            if note:
                log.info("[%s] %s: %s", name, note, nm)
            first = rec.get("first_seen", now) if rec else now
            cars[k] = {"name": nm, "in_stock_at": now, "oos_at": None, "first_seen": first}
        elif p["in_stock"] is False:
            rec = cars.setdefault(k, {"name": nm, "in_stock_at": 0, "oos_at": None, "first_seen": now})
            if not rec.get("oos_at") or rec.get("in_stock_at", 0) > rec["oos_at"]:
                rec["oos_at"] = now
                if rec.get("in_stock_at"):
                    log.info("[%s] STOCK-OUT: %s", name, nm)
    return out


def _process_result(cfg, state, name, raw_prods, once, elapsed, interval):
    prods = clean_products(cfg, raw_prods)
    in_stock_now = {
        k: p for k, p in prods.items()
        if p["in_stock"] is True or (p["in_stock"] is None and not p.get("watched"))
    }
    log.info("[%s] %d Hot Wheels listed, %d in stock (%.1fs)",
             name, len(prods), len(in_stock_now), elapsed)
    if once:
        header = f"== {name} ({len(prods)} found, {len(in_stock_now)} in stock) =="
        print("\n".join([header] + [f"   {fmt(p)}" for p in sorted(prods.values(), key=lambda x: x["name"])]))
    if not prods:
        log.warning("[%s] got 0 results, ignoring this check (run --once --dump to inspect)", name)
        return
    new = decide_alerts(cfg, state, name, prods, in_stock_now, time.time(), interval=interval)
    if new and not once:
        lines = [
            f"- {p['name']} {p.get('price', '')} ({why})"
            + (f"\n  {p['url']}" if p.get("url") else "")
            for p, why in new
        ][:15]
        title = f"Hot Wheels in stock on Blinkit at {name}! {len(new)} new"
        log.info("ALERT: %s\n%s", title, "\n".join(lines))
        send_alerts(cfg, title, lines + [BLINKIT + "/s/?q=hot%20wheels"])
    save_state(state)


def _sleep_interruptible(seconds):
    end = time.time() + max(0, seconds)
    while not STOP_REQUESTED and time.time() < end:
        time.sleep(min(1.0, max(0.1, end - time.time())))


def run_http(cfg, once=False, dump=False, interval=180, jitter=15):
    checker = HttpChecker(cfg, dump=dump)
    state = load_state()
    addrs = cfg["addresses"]
    fail_counts = {a["name"]: 0 for a in addrs}
    fail_alert_at = max(3, int(cfg.get("failure_alert_threshold", 5)))
    log.info("Bot started (mobile HTTP mode). Checking %d address(es) every %ds (+0..%ds jitter).",
             len(addrs), interval, jitter)
    while not STOP_REQUESTED:
        cycle_start = time.time()
        for idx, addr in enumerate(addrs):
            if STOP_REQUESTED:
                break
            name = addr["name"]
            t0 = time.time()
            try:
                raw_prods = checker.check_address(addr)
                fail_counts[name] = 0
                _process_result(cfg, state, name, raw_prods, once, time.time() - t0, interval)
            except Exception as e:
                fail_counts[name] += 1
                log.error("[%s] check failed (%d): %s", name, fail_counts[name], e)
                if fail_counts[name] == fail_alert_at and not once:
                    send_alerts(
                        cfg,
                        f"Hot Wheels bot alert: {fail_alert_at} checks failed at {name}",
                        [str(e)[:300], "Check Termux logs (bot.log)."],
                        call=False,
                    )
            if idx < len(addrs) - 1 and not STOP_REQUESTED:
                _sleep_interruptible(random.uniform(2, 5))
        if once or STOP_REQUESTED:
            break
        elapsed = time.time() - cycle_start
        wait_s = max(15.0, interval - elapsed) + random.uniform(0, jitter)
        log.info("Next check in %.0fs (%.1f min)", wait_s, wait_s / 60)
        _sleep_interruptible(wait_s)


async def run_playwright(cfg, once=False, dump=False, interval=180, jitter=15):
    checker = PlaywrightChecker(cfg, dump=dump)
    await checker.start()
    state = load_state()
    addrs = cfg["addresses"]
    fail_counts = {a["name"]: 0 for a in addrs}
    fail_alert_at = max(3, int(cfg.get("failure_alert_threshold", 5)))
    log.info("Bot started (Playwright mode). Checking every %ds (+0..%ds jitter).", interval, jitter)
    try:
        while not STOP_REQUESTED:
            cycle_start = time.time()
            for addr in addrs:
                if STOP_REQUESTED:
                    break
                name = addr["name"]
                t0 = time.time()
                try:
                    raw_prods = await checker.check_address(addr)
                    fail_counts[name] = 0
                    _process_result(cfg, state, name, raw_prods, once, time.time() - t0, interval)
                except Exception as e:
                    fail_counts[name] += 1
                    log.error("[%s] check failed (%d): %s", name, fail_counts[name], e)
                    if fail_counts[name] == fail_alert_at and not once:
                        send_alerts(
                            cfg,
                            f"Hot Wheels bot alert: {fail_alert_at} checks failed at {name}",
                            [str(e)[:300]],
                            call=False,
                        )
            if once or STOP_REQUESTED:
                break
            elapsed = time.time() - cycle_start
            wait_s = max(15.0, interval - elapsed) + random.uniform(0, jitter)
            log.info("Next check in %.0fs (%.1f min)", wait_s, wait_s / 60)
            for _ in range(int(wait_s)):
                if STOP_REQUESTED:
                    break
                await asyncio.sleep(1)
    finally:
        await checker.stop()


def main():
    ap = argparse.ArgumentParser(description="Blinkit Hot Wheels Alert Bot (Termux Edition)")
    ap.add_argument("--once", action="store_true", help="check once and exit")
    ap.add_argument("--dump", action="store_true", help="save raw responses to ./dumps")
    ap.add_argument("--test-alert", action="store_true", help="send test notification and exit")
    ap.add_argument("--interval", type=int, default=None, help="override poll interval seconds (default 180)")
    ap.add_argument("--playwright", action="store_true", help="use Playwright Chromium (proot-distro only)")
    ap.add_argument("--debug", action="store_true", help="enable verbose debug logs")
    args = ap.parse_args()

    level = logging.DEBUG if args.debug else logging.INFO
    log_handler = RotatingFileHandler(
        HERE / "bot.log", maxBytes=2 * 1024 * 1024, backupCount=2, encoding="utf-8"
    )
    logging.basicConfig(
        level=level,
        format="%(asctime)s %(message)s",
        datefmt="%H:%M:%S",
        handlers=[logging.StreamHandler(), log_handler],
    )

    signal.signal(signal.SIGINT, _handle_stop)
    signal.signal(signal.SIGTERM, _handle_stop)

    cfg = load_config()
    if args.test_alert:
        ok = send_alerts(
            cfg,
            "Test alert: Hot Wheels Bot ready!",
            ["Termux mobile bot chal raha hai. Stock milte hi yaha message aayega."],
        )
        sys.exit(0 if ok else 1)

    interval = max(45, int(args.interval if args.interval is not None else cfg.get("poll_interval_seconds", 180)))
    jitter = max(0, int(cfg.get("jitter_seconds", 15)))
    use_pw = args.playwright or str(cfg.get("http_client", "")).lower() == "playwright"

    if use_pw:
        asyncio.run(run_playwright(cfg, once=args.once, dump=args.dump, interval=interval, jitter=jitter))
    else:
        run_http(cfg, once=args.once, dump=args.dump, interval=interval, jitter=jitter)


if __name__ == "__main__":
    main()
