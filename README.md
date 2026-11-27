# Sagrada Família ticket watch (26–28 Dec 2026)

A GitHub Actions job runs `check.py` every 5 minutes (GitHub's minimum). It reads the same
month calendar the official ticket page loads (no reCAPTCHA) for the 4 official
packages and sends an urgent ntfy push when a watched day opens. Tapping the
push opens that package's booking page. Buying is done by hand.

Each check makes 5 small requests: 1 visitor token and 4 calendars, spaced
1 second apart. That's about 1,400 small requests a day, less than one person
clicking through the booking page a few times.

## What it can and can't see

| Package | 26 Dec | 27 Dec | 28 Dec |
|---|---|---|---|
| Basic (26 €) | ✅ | ✅ | ✅ |
| Guided tour + towers (40 €) | ✅ | ✅ | ✅ |
| Towers (36 €) | ✅ | ❌ | ❌ |
| Guided tour (30 €) | ✅ | ❌ | ❌ |

❌: the calendar marks these days "available" even though every time slot is
sold out (checked in the browser on 27 Nov). The calendar shows whether a day
isn't sold out, not how many seats are left. Seats per time slot come only from
the list the page loads after you pick a date. For these two packages the site
asks for that list only with a reCAPTCHA check (`needsCaptcha: true`). The
site's firewall also returns 403 to headless browsers, so a server can't load
the page to read it either. These days are logged as "not verifiable" instead
of guessed. Guide + towers has `needsCaptcha: false` and its own venue (1783),
and its calendar matches the browser.

Other limits:
- An alert means the day has at least one free ticket, not 8.
- GitHub often starts scheduled runs 5–15+ minutes late.
- The job stops checking after 28 Dec.

## Setup

1. Install the ntfy app (iOS or Android) and subscribe to the topic stored in
   the `NTFY_TOPIC` repo secret.
2. Go to **Actions → Sagrada Família ticket check → Run workflow** and tick
   **test_push** to confirm the phone gets the alert.
3. A low-priority "still running" push arrives daily at about 09:07 Barcelona
   time. If a check fails, the job turns red, GitHub emails you, and a warning
   push is sent at most about once an hour.

## Local run

```
python3 check.py --dry-run                 # check once, print only
python3 check.py --dry-run --pretend-day 3 # simulate an alert on a day that is on sale
NTFY_TOPIC=... python3 check.py --test-push
```
