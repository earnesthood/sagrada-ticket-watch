#!/usr/bin/env python3
"""Sagrada Família ticket watcher for 26-28 Dec 2026.

Step 1, every run: read the month calendar the official ticket page
(tickets.sagradafamilia.org) loads, which needs no reCAPTCHA. That is
1 token request + 4 small calendar requests.

Step 2, only when needed: for the Towers and Guided tour packages the
calendar can say "available" while every time slot is sold out. So when the
calendar says "available" on a watched day, open the official page in a
real (headless) Chrome, click that date, and read the time-slot list the page
itself receives. Each slot carries its seats left ("totalAvailability").
The page runs its own reCAPTCHA check as it would for any visitor; nothing is
disguised, solved or reused. It never adds to a cart.

Alerts are sent as phone pushes through ntfy.sh.

Usage:
  python3 check.py               check once (pushes only if NTFY_TOPIC is set)
  python3 check.py --dry-run     check once, print what it would push
  python3 check.py --test-push   send a test push to NTFY_TOPIC and exit
  python3 check.py --pretend-day 3
                                 also treat 3 Dec as watched, to test the
                                 whole path against a day that is on sale
  python3 check.py --no-browser  skip step 2
Env:
  NTFY_TOPIC   ntfy.sh topic to push to (keep it secret: topics are public)
  HEARTBEAT    "true" to also push a low-priority "still running" note
"""
import argparse
import datetime as dt
import json
import os
import sys
import urllib.error
import urllib.parse
import urllib.request
from zoneinfo import ZoneInfo

API = "https://services.clorian.com"
SITE = "https://tickets.sagradafamilia.org"
# Public key built into the ticket site's own page (window.pos.apiKey).
FRONTEND_KEY = "thesagradafamiliafrontendoftomorrow"
POS_ID = "649"
UA = "availability-check/1.0"
TZ = ZoneInfo("Europe/Madrid")

YEAR, MONTH = 2026, 12
WATCH_DAYS = [26, 27, 28]
LAST_DAY = dt.date(YEAR, MONTH, max(WATCH_DAYS))


class Product:
    def __init__(self, name, pid, venue, slug, slot_venue=None):
        self.name, self.pid, self.venue = name, pid, venue
        self.link = f"{SITE}/en/1-individual/{pid}-{slug}"
        # Venue whose time slots decide availability (tower / guided tour).
        # Set only where the calendar alone can't be trusted.
        self.slot_venue = slot_venue


PRODUCTS = [
    Product("Basic ticket (26 EUR)", 4375, "1", "sagrada-familia"),
    Product("Towers (36 EUR)", 4443, "1", "sagrada-familia-with-towers", slot_venue=3),
    Product("Guided tour (30 EUR)", 4374, "1", "sagrada-familia-with-guided-tour",
            slot_venue=1640),
    Product("Guided tour + towers (40 EUR)", 4779, "1783",
            "sagrada-familia-with-guide-and-visit-to-the-towers"),
]

# Hosts the headless browser doesn't need (ads/analytics/chat). Blocking them,
# plus images and fonts, keeps each page load light for the site.
BLOCK_HOSTS = ("googletagmanager.com", "google-analytics.com", "analytics.google.com",
               "doubleclick.net", "facebook.net", "facebook.com", "hotjar.com",
               "clarity.ms", "tiktok.com", "bing.com", "cookiebot.com",
               "onetrust.com", "cookielaw.org")


def http(method, url, headers=None, body=None, timeout=20):
    req = urllib.request.Request(url, data=body, method=method, headers={
        "User-Agent": UA, "Accept": "application/json", "Origin": SITE,
        **(headers or {})})
    with urllib.request.urlopen(req, timeout=timeout) as r:
        return r.read()


def get_token():
    q = urllib.parse.urlencode({"secretKey": FRONTEND_KEY})
    return json.loads(http("POST", f"{API}/user/api/oauth/token?{q}"))["access_token"]


def month_availability(token, product):
    params = {"venueId": product.venue, "minTickets": "1",
              "month": str(MONTH), "year": str(YEAR)}
    url = (f"{API}/catalog/salesGroups/1/product/{product.pid}/availability?"
           + urllib.parse.urlencode(params))
    data = json.loads(http("GET", url, {
        "Authorization": f"Bearer {token}", "pos": POS_ID, "Accept-Language": "en"}))
    if not isinstance(data, dict) or "errorCode" in data:
        raise RuntimeError(f"unexpected reply: {str(data)[:200]}")
    if not data:
        raise RuntimeError("empty calendar (API change?)")
    return data


def browser_slots(jobs, block=True):
    """jobs: list of (product, day). Returns {(pid, day): slots list or Exception}.

    Each slot is (HH:MM, seats_left). Opens the official page per job,
    clicks the date, and reads the page's own time-slot response.
    """
    from playwright.sync_api import sync_playwright  # only needed for step 2

    results = {}
    with sync_playwright() as p:
        try:
            browser = p.chromium.launch(channel="chrome", headless=True)
        except Exception:  # noqa: BLE001  (no system Chrome: use Playwright's)
            browser = p.chromium.launch(headless=True)
        ctx = browser.new_context(locale="en-GB", timezone_id="Europe/Madrid",
                                  viewport={"width": 1280, "height": 900})

        def route(r):
            host = urllib.parse.urlparse(r.request.url).hostname or ""
            if (r.request.resource_type in ("image", "media", "font")
                    or any(host == h or host.endswith("." + h) for h in BLOCK_HOSTS)):
                return r.abort()
            return r.continue_()
        if block:
            ctx.route("**/*", route)

        for product, day in jobs:
            date = f"{YEAR}-{MONTH:02d}-{day:02d}"
            page = ctx.new_page()
            seen, consoles = [], []
            page.on("request", lambda req: "/events/available" in req.url and seen.append(
                req.url.split("recaptcha=")[0] + "..."))
            page.on("console", lambda m: m.type in ("error", "warning") and consoles.append(
                f"{m.type}: {m.text[:400]}"))
            page.on("response", lambda r: "services.clorian" in r.url and consoles.append(
                f"HTTP {r.status} {r.request.method} {r.url.split('?')[0]}"))
            page.on("requestfailed", lambda r: consoles.append(
                f"FAILED {r.method} {r.url.split('?')[0][:90]} {r.failure}"))
            try:
                page.goto(product.link, wait_until="domcontentloaded", timeout=45000)
                label = f", {day} {dt.date(YEAR, MONTH, day):%B} {YEAR}"
                btn = page.locator(f'[aria-label$="{label}"]')
                nxt = page.get_by_role("button", name="Move forward to switch to the next month.")
                nxt.first.wait_for(timeout=30000)
                for _ in range(3):
                    if btn.count():
                        break
                    nxt.first.click()
                    page.wait_for_timeout(800)
                btn.first.wait_for(timeout=15000)
                # The labels start as "Not available." until the month's data
                # arrives; wait for the real state.
                try:
                    page.wait_for_function(
                        """l => [...document.querySelectorAll('[aria-label]')]
                             .some(b => b.getAttribute('aria-label').endsWith(l)
                                   && !b.getAttribute('aria-label').startsWith('Not available'))""",
                        arg=label, timeout=15000)
                except Exception:  # noqa: BLE001
                    results[(product.pid, day)] = []  # page itself says sold out
                    continue

                def wanted(resp, venue=product.slot_venue):
                    u = resp.url
                    return ("/events/available" in u and f"startDateFrom={date}" in u
                            and f"venueId={venue}" in u)
                with page.expect_response(wanted, timeout=30000) as info:
                    btn.first.click()
                resp = info.value
                if resp.status != 200:
                    raise RuntimeError(f"time-slot list refused (HTTP {resp.status})")
                events = resp.json()
                if not isinstance(events, list):
                    raise RuntimeError(f"unexpected time-slot reply: {str(events)[:150]}")
                results[(product.pid, day)] = [
                    (e["startDatetime"][11:16], int(e.get("totalAvailability") or 0))
                    for e in events if e.get("status") == "enabled"]
            except Exception as e:  # noqa: BLE001
                extra = f" (slot requests seen: {seen})" if seen else ""
                results[(product.pid, day)] = RuntimeError(f"{type(e).__name__}: "
                                                           f"{str(e)[:200]}{extra}")
                debug_page(page, f"{product.pid}-{day}", consoles)
            finally:
                page.close()
        browser.close()
    return results


def debug_page(page, tag, consoles):
    """Print what the browser saw and save a screenshot under debug/."""
    try:
        os.makedirs("debug", exist_ok=True)
        page.screenshot(path=f"debug/{tag}.png", full_page=True)
        text = page.evaluate("document.body ? document.body.innerText : ''")[:600]
        labels = page.evaluate(
            "[...document.querySelectorAll('[aria-label]')].map(b=>b.getAttribute('aria-label'))"
            ".slice(0,12)")
        print(f"  debug {tag}: url={page.url} title={page.title()!r}\n"
              f"    text={' '.join(text.split())[:500]!r}\n    aria={labels}\n"
              f"    console/http={consoles[:25]}")
    except Exception as e:  # noqa: BLE001
        print(f"  debug {tag}: failed: {e}")


def push(topic, title, message, priority="default", tags="", click=None, dry=False):
    if dry or not topic:
        print(f"[push{' (dry run)' if dry else ' skipped: no NTFY_TOPIC'}] "
              f"{priority} | {title} | {message} | {click or ''}")
        return
    headers = {"Title": title, "Priority": priority, "Tags": tags}
    if click:
        headers["Click"] = click
    req = urllib.request.Request(f"https://ntfy.sh/{topic}", data=message.encode(),
                                 method="POST", headers={"User-Agent": UA, **headers})
    urllib.request.urlopen(req, timeout=20).read()


def weekday(d):
    return dt.date(YEAR, MONTH, d).strftime("%a %-d %b")


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--dry-run", action="store_true")
    ap.add_argument("--test-push", action="store_true")
    ap.add_argument("--no-browser", action="store_true")
    ap.add_argument("--no-block", action="store_true",
                    help="don't skip images/trackers in the browser step")
    ap.add_argument("--pretend-day", type=int, action="append", default=[])
    args = ap.parse_args()
    topic = os.environ.get("NTFY_TOPIC", "").strip()
    now = dt.datetime.now(TZ)

    if args.test_push:
        push(topic, "Sagrada monitor: test", "Test alert. If you see this, alerts work.",
             tags="white_check_mark", dry=args.dry_run)
        return 0

    if now.date() > LAST_DAY:
        print(f"{now:%Y-%m-%d %H:%M} past {LAST_DAY}; nothing left to watch.")
        return 0

    days = sorted(set(WATCH_DAYS + args.pretend_day))
    days = [d for d in days if dt.date(YEAR, MONTH, d) >= now.date() or d in args.pretend_day]

    openings = []          # (product, day, detail)
    to_verify = []         # (product, day) needing the browser step
    api_errors, slot_errors = [], []

    # Step 1: calendars.
    try:
        token = get_token()
    except Exception as e:  # noqa: BLE001
        token, api_errors = None, [f"token: {e}"]
    for product in PRODUCTS if token else []:
        try:
            cal = month_availability(token, product)
        except Exception as e:  # noqa: BLE001
            api_errors.append(f"{product.name}: {e}")
            continue
        states = []
        for d in days:
            status = cal.get(f"{YEAR}-{MONTH:02d}-{d:02d}", "missing")
            states.append(f"{d}={status}")
            if status in ("no-availability", "missing"):
                continue
            if product.slot_venue:
                to_verify.append((product, d))
            else:
                openings.append((product, d, "the calendar shows it as available."))
        print(f"{now:%Y-%m-%d %H:%M} calendar  {product.name}: {', '.join(states)}")

    # Step 2: time slots, for days the calendar can't settle.
    if to_verify and args.no_browser:
        slot_errors = [f"{p.name} {d} Dec: not verified (--no-browser)" for p, d in to_verify]
    elif to_verify:
        try:
            res = browser_slots(to_verify, block=not args.no_block)
        except Exception as e:  # noqa: BLE001
            res = {(p.pid, d): e for p, d in to_verify}
        for product, d in to_verify:
            r = res.get((product.pid, d))
            if isinstance(r, Exception) or r is None:
                slot_errors.append(f"{product.name} {d} Dec: {r}")
                print(f"{now:%Y-%m-%d %H:%M} slots     {product.name} {d} Dec: ERROR {r}")
                continue
            free = [(t, n) for t, n in r if n > 0]
            print(f"{now:%Y-%m-%d %H:%M} slots     {product.name} {d} Dec: {len(r)} slots, "
                  f"{sum(n for _, n in free)} seats left"
                  + (f" -> {', '.join(f'{t} ({n})' for t, n in free)}" if free else ""))
            if free:
                best = max(n for _, n in free)
                detail = (", ".join(f"{t}: {n} left" for t, n in free)
                          + f". Most in one slot: {best}.")
                openings.append((product, d, detail))

    # Alerts.
    for product, d, detail in openings:
        push(topic, f"Sagrada tickets: {weekday(d)}",
             f"{product.name} on {weekday(d)}: {detail} Tap to open the booking page.",
             priority="urgent", tags="rotating_light,ticket", click=product.link,
             dry=args.dry_run)
    if openings:
        print(f"OPENINGS: {[(p.name, d) for p, d, _ in openings]}")

    failed = False
    if api_errors:
        print("API ERRORS:\n  " + "\n  ".join(api_errors), file=sys.stderr)
        if now.minute < 10:  # about one push (and one red run) per hour
            push(topic, "Sagrada monitor: check failed", "; ".join(api_errors)[:300],
                 priority="high", tags="warning", dry=args.dry_run)
            failed = True
    if slot_errors:
        print("TIME-SLOT CHECK ERRORS:\n  " + "\n  ".join(slot_errors), file=sys.stderr)
        if now.minute < 10 and now.hour % 3 == 0:  # about every 3 hours
            push(topic, "Sagrada monitor: tower/tour check failed",
                 "Couldn't verify: " + "; ".join(slot_errors)[:280],
                 priority="high", tags="warning", dry=args.dry_run)
            failed = True

    if os.environ.get("HEARTBEAT", "").lower() == "true" and not openings:
        note = "all 4 packages checked" if not (api_errors or slot_errors) else \
            f"{len(api_errors) + len(slot_errors)} check(s) failing, see GitHub"
        push(topic, "Sagrada monitor: still running",
             f"No tickets for {', '.join(f'{d} Dec' for d in days)} yet ({note}).",
             priority="min", tags="hourglass", dry=args.dry_run)
    return 1 if failed else 0


if __name__ == "__main__":
    sys.exit(main())
