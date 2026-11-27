#!/usr/bin/env python3
"""Sagrada Família ticket watcher for 26-28 Dec 2026.

Reads the month calendar the official ticket page (tickets.sagradafamilia.org)
loads, which needs no reCAPTCHA, and sends a phone push through ntfy.sh when a
watched day opens. Per check: 1 token request + 4 small calendar requests.
It never adds to a cart.

Known blind spot: for the Towers and Guided tour packages the calendar marks
27-28 Dec "available" while every time slot is sold out. Real seats per slot
come only from the page's time-slot list, which needs reCAPTCHA, and the site's
firewall refuses headless browsers (HTTP 403), so those days are reported as
"not verifiable" rather than guessed.

Usage:
  python3 check.py               check once (pushes only if NTFY_TOPIC is set)
  python3 check.py --dry-run     check once, print what it would push
  python3 check.py --test-push   send a test push to NTFY_TOPIC and exit
  python3 check.py --pretend-day 3
                                 also treat 3 Dec as watched, to test an alert
                                 against a day that really is on sale
Env:
  NTFY_TOPIC   ntfy.sh topic to push to (keep it secret: topics are public)
  HEARTBEAT    "true" to also push a low-priority "still running" note
"""
import argparse
import datetime as dt
import json
import os
import sys
import time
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
    def __init__(self, name, pid, venue, slug, untrusted=()):
        self.name, self.pid, self.venue = name, pid, venue
        self.link = f"{SITE}/en/1-individual/{pid}-{slug}"
        # Days where the calendar says "available" while every slot is sold
        # out (checked in the browser on 27 Nov 2026).
        self.untrusted = set(untrusted)


PRODUCTS = [
    Product("Basic ticket (26 EUR)", 4375, "1", "sagrada-familia"),
    Product("Towers (36 EUR)", 4443, "1", "sagrada-familia-with-towers", {27, 28}),
    Product("Guided tour (30 EUR)", 4374, "1", "sagrada-familia-with-guided-tour", {27, 28}),
    # This package's calendar belongs to its own venue (1783); with it the
    # API matches what the browser calendar shows.
    Product("Guided tour + towers (40 EUR)", 4779, "1783",
            "sagrada-familia-with-guide-and-visit-to-the-towers"),
]


def http(method, url, headers=None, timeout=20):
    req = urllib.request.Request(url, method=method, headers={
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


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--dry-run", action="store_true")
    ap.add_argument("--test-push", action="store_true")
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

    openings, blind, errors = [], [], []
    try:
        token = get_token()
    except Exception as e:  # noqa: BLE001
        token, errors = None, [f"token: {e}"]

    for i, product in enumerate(PRODUCTS if token else []):
        if i:
            time.sleep(1)  # space the calls out instead of sending a burst
        try:
            cal = month_availability(token, product)
        except Exception as e:  # noqa: BLE001
            errors.append(f"{product.name}: {e}")
            continue
        states = []
        for d in days:
            status = cal.get(f"{YEAR}-{MONTH:02d}-{d:02d}", "missing")
            states.append(f"{d}={status}")
            if status in ("no-availability", "missing"):
                continue
            if d in product.untrusted and d not in args.pretend_day:
                blind.append(f"{product.name} {d} Dec")
                continue
            openings.append((product, d))
        print(f"{now:%Y-%m-%d %H:%M} {product.name}: {', '.join(states)}")

    for product, d in openings:
        wd = dt.date(YEAR, MONTH, d).strftime("%a %-d %b")
        push(topic, f"Sagrada tickets: {wd}",
             f"{product.name} shows availability on {wd}. "
             f"Tap to open the booking page and pick a time fast.",
             priority="urgent", tags="rotating_light,ticket", click=product.link,
             dry=args.dry_run)
    if openings:
        print(f"OPENINGS: {[(p.name, d) for p, d in openings]}")
    if blind:
        print(f"Not verifiable by script (calendar unreliable): {', '.join(blind)}")

    if errors:
        print("ERRORS:\n  " + "\n  ".join(errors), file=sys.stderr)
        # At most about one push (and one red run / GitHub email) per hour.
        if now.minute < 10:
            push(topic, "Sagrada monitor: check failed", "; ".join(errors)[:300],
                 priority="high", tags="warning", dry=args.dry_run)
            return 1
        return 0

    if os.environ.get("HEARTBEAT", "").lower() == "true" and not openings:
        push(topic, "Sagrada monitor: still running",
             f"No tickets for {', '.join(f'{d} Dec' for d in days)} yet.",
             priority="min", tags="hourglass", dry=args.dry_run)
    return 0


if __name__ == "__main__":
    sys.exit(main())
