"""Pokemon TCG restock monitor -> Telegram alerts.

Usage:
  python monitor.py              run forever, checking every N seconds (see config.json)
  python monitor.py --once       do a single check and print what was found
  python monitor.py --test       send a test Telegram message
  python monitor.py --chat-id    print your chat ID (message your bot first)

Only uses Python's standard library: nothing to install.
"""
import html
import json
import os
import random
import re
import shutil
import subprocess
import sys
import time
import unicodedata
import urllib.error
import urllib.parse
import urllib.request
from datetime import datetime
from pathlib import Path

HERE = Path(__file__).resolve().parent
CONFIG_FILE = HERE / "config.json"
STATE_FILE = HERE / "state.json"
LOG_FILE = HERE / "monitor.log"

USER_AGENT = ("Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 "
              "(KHTML, like Gecko) Chrome/131.0 Safari/537.36")


# ---------------------------------------------------------------- utilities

def log(msg):
    line = f"[{datetime.now():%Y-%m-%d %H:%M:%S}] {msg}"
    print(line, flush=True)
    with open(LOG_FILE, "a", encoding="utf-8") as f:
        f.write(line + "\n")


def load_json(path, default):
    try:
        return json.loads(path.read_text(encoding="utf-8"))
    except FileNotFoundError:
        return default


def save_json(path, data):
    tmp = path.with_suffix(".tmp")
    tmp.write_text(json.dumps(data, indent=2, ensure_ascii=False), encoding="utf-8")
    tmp.replace(path)


def normalise(text):
    text = unicodedata.normalize("NFKD", html.unescape(text))
    text = "".join(c for c in text if not unicodedata.combining(c))
    return re.sub(r"\s+", " ", text).lower().strip()


class Blocked(Exception):
    pass


CURL = shutil.which("curl.exe") or shutil.which("curl")
HEADERS = {
    "User-Agent": USER_AGENT,
    "Accept": "text/html,application/xhtml+xml,application/json;q=0.9,*/*;q=0.8",
    "Accept-Language": "en-GB,en;q=0.9",
}


def _fetch_curl(url, timeout):
    cmd = [CURL, "-s", "-L", "--compressed", "-m", str(timeout), "-w", "\n%{http_code}"]
    for k, v in HEADERS.items():
        cmd += ["-H", f"{k}: {v}"]
    r = subprocess.run(cmd + [url], capture_output=True, timeout=timeout + 10)
    out = r.stdout.decode("utf-8", "replace")
    body, _, code = out.rpartition("\n")
    if r.returncode != 0:
        raise Blocked(f"no response (curl exit {r.returncode})")
    if code in ("401", "403", "429", "503"):
        raise Blocked(f"HTTP {code}")
    if not code.startswith("2"):
        raise Exception(f"HTTP {code}")
    return body


def _fetch_urllib(url, timeout):
    req = urllib.request.Request(url, headers=HEADERS)
    try:
        with urllib.request.urlopen(req, timeout=timeout) as r:
            return r.read().decode("utf-8", "replace")
    except urllib.error.HTTPError as e:
        if e.code in (401, 403, 429, 503):
            raise Blocked(f"HTTP {e.code}")
        raise
    except (TimeoutError, urllib.error.URLError) as e:
        raise Blocked(str(getattr(e, "reason", e))[:120])


def fetch(url, timeout=30):
    body = _fetch_curl(url, timeout) if CURL else _fetch_urllib(url, timeout)
    low = body[:5000].lower()
    if "pardon our interruption" in low or "access denied" in low or "captcha" in low:
        raise Blocked("bot-check page")
    return body


# ---------------------------------------------------------------- matching

def is_wanted(title, cfg):
    t = normalise(title)
    if not any(normalise(w) in t for w in cfg["must_include_any"]):
        return False
    if any(normalise(x) in t for x in cfg["exclude_if_contains"]):
        return False
    return any(re.search(r"\b" + re.escape(normalise(p)) + r"\b", t)
               for p in cfg["product_types"])


# ---------------------------------------------------------------- parsers
# Each parser returns a list of dicts: {title, url, in_stock (True/False/None)}

def parse_johnlewis(page, base):
    m = re.search(r'<script id="__NEXT_DATA__"[^>]*>(.*?)</script>', page, re.S)
    if not m:
        return []
    data = json.loads(m.group(1))
    products = (data.get("props", {}).get("pageProps", {})
                .get("productListingData", {}).get("products", []))
    out = []
    for p in products:
        out.append({
            "title": p.get("title", ""),
            "url": urllib.parse.urljoin(base, p.get("url", "")),
            "in_stock": (not p.get("outOfStock", True)) and bool(p.get("isAvailableToOrder")),
        })
    return out


def parse_waterstones(page, base):
    out = []
    for href, title in re.findall(
            r'<a class="title[^"]*"[^>]*href="([^"]+)"[^>]*>(.*?)</a>', page, re.S):
        out.append({"title": html.unescape(re.sub("<[^>]+>", "", title)),
                    "url": urllib.parse.urljoin(base, href), "in_stock": None})
    return out


def parse_generic(page, base):
    """Best-effort: read schema.org JSON-LD Product / ItemList blocks."""
    out = []
    for block in re.findall(
            r'<script[^>]+application/ld\+json[^>]*>(.*?)</script>', page, re.S | re.I):
        try:
            data = json.loads(block.strip())
        except ValueError:
            continue
        stack = data if isinstance(data, list) else [data]
        while stack:
            node = stack.pop()
            if isinstance(node, list):
                stack.extend(node)
                continue
            if not isinstance(node, dict):
                continue
            for key in ("@graph", "itemListElement", "item"):
                if key in node:
                    stack.append(node[key])
            if node.get("@type") == "Product" and node.get("name"):
                offers = node.get("offers") or {}
                if isinstance(offers, list):
                    offers = offers[0] if offers else {}
                avail = str(offers.get("availability", ""))
                out.append({
                    "title": node["name"],
                    "url": urllib.parse.urljoin(base, node.get("url") or offers.get("url") or base),
                    "in_stock": ("InStock" in avail or "LimitedAvailability" in avail) if avail else None,
                })
    return out


PARSERS = {"johnlewis": parse_johnlewis, "waterstones": parse_waterstones,
           "generic": parse_generic}


def product_page_in_stock(url):
    """Look up stock on a product page when the search page didn't say."""
    page = fetch(url)
    found = parse_generic(page, url)
    for p in found:
        if p["in_stock"] is not None:
            return p["in_stock"]
    low = normalise(re.sub("<[^>]+>", " ", page))
    if re.search(r"out of stock|currently unavailable|sold out|not available", low):
        return False
    if re.search(r"add to (basket|bag|cart)|usually dispatched|in stock", low):
        return True
    return None


# ---------------------------------------------------------------- telegram

def telegram(cfg, text):
    token, chat = cfg["telegram_bot_token"], cfg["telegram_chat_id"]
    if "PASTE" in token or "PASTE" in str(chat):
        log("Telegram not configured yet; would have sent:\n" + text)
        return False
    data = urllib.parse.urlencode({"chat_id": chat, "text": text,
                                   "disable_web_page_preview": "false"}).encode()
    try:
        with urllib.request.urlopen(
                f"https://api.telegram.org/bot{token}/sendMessage", data=data, timeout=20) as r:
            return json.loads(r.read()).get("ok", False)
    except Exception as e:  # never let a Telegram hiccup kill the monitor
        log(f"Telegram send failed: {e}")
        return False


def print_chat_id(cfg):
    token = cfg["telegram_bot_token"]
    with urllib.request.urlopen(f"https://api.telegram.org/bot{token}/getUpdates", timeout=20) as r:
        updates = json.loads(r.read()).get("result", [])
    chats = {u["message"]["chat"]["id"]: u["message"]["chat"].get("first_name", "")
             for u in updates if "message" in u}
    if not chats:
        print("No messages found. Open your bot in Telegram, send it any message, then run this again.")
    for cid, name in chats.items():
        print(f"chat ID: {cid}   ({name})")


# ---------------------------------------------------------------- main loop

def check_all(cfg, state, verbose=False):
    site_status = state.setdefault("_site_status", {})
    products = state.setdefault("products", {})

    for site, scfg in cfg["sites"].items():
        if not scfg.get("enabled", True):
            continue
        parser = PARSERS[scfg.get("parser", "generic")]
        matches, error = {}, None
        for url in scfg["search_urls"]:
            try:
                page = fetch(url)
                for p in parser(page, url):
                    if is_wanted(p["title"], cfg):
                        matches[p["url"]] = p
            except Blocked as e:
                error = str(e)
            except Exception as e:
                error = f"error: {e}"
            time.sleep(random.uniform(2, 5))   # be polite between requests

        # Report site reachability changes (once, not every loop)
        new_status = "blocked: " + error if error and not matches else "ok"
        if site_status.get(site) != new_status:
            log(f"{site}: {new_status}")
            site_status[site] = new_status

        for url, p in matches.items():
            if p["in_stock"] is None:
                try:
                    p["in_stock"] = product_page_in_stock(url)
                except Exception as e:
                    log(f"{site}: couldn't read product page {url}: {e}")
                time.sleep(random.uniform(2, 4))

            prev = products.get(url, {}).get("in_stock")
            if verbose:
                log(f"{site}: {'IN STOCK' if p['in_stock'] else 'out of stock'} - {p['title']}")
            if p["in_stock"] and not prev:
                msg = f"RESTOCK at {site}!\n{p['title']}\n{url}"
                log(msg.replace("\n", " | "))
                telegram(cfg, msg)
            products[url] = {"site": site, "title": p["title"], "in_stock": p["in_stock"],
                             "last_seen": datetime.now().isoformat(timespec="seconds")}

        if verbose and not matches and not error:
            log(f"{site}: no matching products listed right now")


def main():
    cfg = load_json(CONFIG_FILE, None)
    if cfg is None:
        sys.exit("config.json not found next to monitor.py")
    # On GitHub Actions the Telegram details come from repository secrets.
    for env_name, key in (("TELEGRAM_BOT_TOKEN", "telegram_bot_token"),
                          ("TELEGRAM_CHAT_ID", "telegram_chat_id")):
        if os.environ.get(env_name):
            cfg[key] = os.environ[env_name]
    args = set(sys.argv[1:])

    if "--chat-id" in args:
        return print_chat_id(cfg)
    if "--test" in args:
        ok = telegram(cfg, "Test from your Pokemon restock monitor. Alerts will arrive here.")
        return print("Sent!" if ok else "Not sent - check the token and chat ID in config.json.")

    state = load_json(STATE_FILE, {})
    if "--once" in args:
        check_all(cfg, state, verbose=True)
        save_json(STATE_FILE, state)
        return

    log(f"Monitor started; checking every ~{cfg['check_every_seconds']}s. Press Ctrl+C to stop.")
    while True:
        try:
            check_all(cfg, state)
            save_json(STATE_FILE, state)
        except KeyboardInterrupt:
            raise
        except Exception as e:
            log(f"Unexpected error (will retry): {e}")
        time.sleep(cfg["check_every_seconds"] * random.uniform(0.85, 1.15))


if __name__ == "__main__":
    try:
        main()
    except KeyboardInterrupt:
        log("Stopped.")
