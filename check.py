#!/usr/bin/env python3
"""Sagrada Família ticket watcher for 26-28 Dec 2026.

Reads the same month-availability data the official ticket page
(tickets.sagradafamilia.org) loads for its calendar, which needs no
reCAPTCHA, and sends a phone push through ntfy.sh when a watched day opens.

Per check: 1 token request + 4 small availability requests.
It never adds to a cart and never touches the reCAPTCHA-protected
time-slot endpoint.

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

# name, product id, extra query params, buy link, days where the day-level
# data is known to say "available" while every time slot is sold out
# (seen in the browser on 27 Nov 2026), so it can't be trusted there.
PRODUCTS = [
    ("Basic ticket (26 EUR)", 4375, {"venueId": "1"},
     f"{SITE}/en/1-individual/4375-sagrada-familia", set()),
    ("Towers (36 EUR)", 4443, {"venueId": "1"},
     f"{SITE}/en/1-individual/4443-sagrada-familia-with-towers", {27, 28}),
    ("Guided tour (30 EUR)", 4374, {"venueId": "1"},
     f"{SITE}/en/1-individual/4374-sagrada-familia-with-guided-tour", {27, 28}),
    # This product returns nothing when venueId=1 is sent.
    ("Guided tour + towers (40 EUR)", 4779, {},
     f"{SITE}/en/1-individual/4779-sagrada-familia-with-guide-and-visit-to-the-towers", set()),
]


def http(method, url, headers=None, body=None, timeout=20):
    req = urllib.request.Request(url, data=body, method=method, headers={
        "User-Agent": UA, "Accept": "application/json", "Origin": SITE,
        **(headers or {})})
    with urllib.request.urlopen(req, timeout=timeout) as r:
        return r.read()


def get_token():
    q = urllib.parse.urlencode({"secretKey": FRONTEND_KEY})
    data = json.loads(http("POST", f"{API}/user/api/oauth/token?{q}"))
    return data["access_token"]


def month_availability(token, product_id, extra):
    params = {**extra, "minTickets": "1", "month": str(MONTH), "year": str(YEAR)}
    url = (f"{API}/catalog/salesGroups/1/product/{product_id}/availability?"
           + urllib.parse.urlencode(params))
    data = json.loads(http("GET", url, {
        "Authorization": f"Bearer {token}", "pos": POS_ID, "Accept-Language": "en"}))
    if not isinstance(data, dict) or "errorCode" in data:
        raise RuntimeError(f"unexpected reply for {product_id}: {str(data)[:200]}")
    if not data:
        raise RuntimeError(f"empty calendar for {product_id} (API change?)")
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

    for name, pid, extra, link, untrusted in PRODUCTS if token else []:
        try:
            cal = month_availability(token, pid, extra)
        except Exception as e:  # noqa: BLE001
            errors.append(f"{name}: {e}")
            continue
        states = []
        for d in days:
            status = cal.get(f"{YEAR}-{MONTH:02d}-{d:02d}", "missing")
            states.append(f"{d}={status}")
            if status in ("no-availability", "missing"):
                continue
            if d in untrusted and d not in args.pretend_day:
                blind.append(f"{name} {d} Dec")
                continue
            openings.append((name, d, link, status))
        print(f"{now:%Y-%m-%d %H:%M} {name}: {', '.join(states)}")

    for name, d, link, status in openings:
        wd = dt.date(YEAR, MONTH, d).strftime("%a %-d %b")
        push(topic, f"Sagrada tickets: {wd}",
             f"{name} shows availability on {wd} ({status}). "
             f"Tap to open the booking page and pick a time fast.",
             priority="urgent", tags="rotating_light,ticket", click=link, dry=args.dry_run)
    if openings:
        print(f"OPENINGS: {[(n, d) for n, d, _, _ in openings]}")
    if blind:
        print(f"Not checkable here (day-level data unreliable): {', '.join(blind)}")

    if errors:
        print("ERRORS:\n  " + "\n  ".join(errors), file=sys.stderr)
        # At most about one error push per hour, so a broken API doesn't spam.
        if now.minute < 10:
            push(topic, "Sagrada monitor: check failed",
                 "; ".join(errors)[:300], priority="high", tags="warning", dry=args.dry_run)
        return 1

    if os.environ.get("HEARTBEAT", "").lower() == "true" and not openings:
        push(topic, "Sagrada monitor: still running",
             f"No tickets for {', '.join(f'{d} Dec' for d in days)} yet.",
             priority="min", tags="hourglass", dry=args.dry_run)
    return 0


if __name__ == "__main__":
    sys.exit(main())
