# amznTracker

Watches **shared Amazon wishlists**, stores every price in SQLite and emails you when something changes:
price drop or rise, unavailable, back in stock, added to or removed from the list.
It comes with a small web dashboard.

> **Status:** work in progress (multi-user version not yet released).

Not affiliated with, endorsed by or sponsored by Amazon. "Amazon" is a trademark of Amazon.com, Inc. or its affiliates.

## Features

- Dashboard: prices, change since last time, low/high, history chart (click a row), *Check now*,
  add/pause/remove lists, check interval, minimum change %, test email, recent checks, log.
- Keepa link and 12-month Keepa chart per item, including other sellers.
- Alert emails for each person: their own threshold (small changes add up), on/off switch, and
  muting of single items. An email when a list fails 3 checks in a row (to its followers and the admin).
- Accounts by invitation: each person follows their own lists; a list followed by several people is fetched once.
- Price history belongs to the product (per Amazon site), not to a list: it is kept when no list
  has the product any more, and comes back (chart, low/high, "Tracked since") when any list has it again.
- Python standard library only: no dependencies, no browser, no Amazon login.

## How it works

Lists must be **Shared** (or Public) in Amazon. The tracker fetches
`https://www.<site>/hz/wishlist/ls/<LIST_ID>` without signing in, and follows the
"show more" link for long lists. Checks run every 60 minutes by default, plus a random 0–5 minute
delay, with 5–15 s between lists. If Amazon refuses a page (HTTP 503 or 429, usually its
robot check), the tracker waits 1–2 minutes and tries once more before counting the check as failed.

| File | What it does |
| --- | --- |
| `app/wishlist.py` | Fetches and parses a wishlist page (ASIN, title, price, image). Detects robot-check pages, retries a refused page once, and describes unexpected pages for the logs. |
| `app/tracker.py` | SQLite (`lists`, `items`, `prices` keyed by site + ASIN, `runs`, `settings`), versioned migrations (a copy of the database is saved first), change detection, emails. Also a CLI. |
| `app/auth.py` | Accounts: scrypt passwords, sessions, invites, password resets, sign-in rate limits. |
| `app/server.py` | Web server + scheduler thread. Session cookie, CSRF token, Origin check, proxy/HTTPS handling. |
| `app/static/index.html` | The dashboard (no external scripts). |
| `tests/` | Unit tests (`python3 -m unittest discover -s tests -t .`). |

## Run with Docker

```bash
cp .env.example .env      # fill in, then: chmod 600 .env
docker compose up -d --build
```

The dashboard is on `http://127.0.0.1:8090`.

## First start and accounts

1. On first start the service prints a one-time **setup code** to its log
   (`docker logs amzntracker 2>&1 | grep "SETUP CODE"`). It is never shown on the dashboard.
2. Open the dashboard, enter the code and choose the admin password (12+ characters).
   The admin's email is `ADMIN_EMAIL` (or `MAIL_TO`) unless you change it there.
3. Invite people from the **Invites** card. Each link works once, for 7 days; send it yourself.
   There is no open sign-up.
4. Forgotten passwords: "Forgot password?" emails a one-hour link (needs SMTP and `BASE_URL`).

Each person can follow up to 10 lists, 50 in total, so the service stays gentle with Amazon.

## Exposing it to the internet

The built-in web server is Python's `http.server`, which isn't hardened for direct internet
exposure. Keep the container bound to `127.0.0.1` and put a TLS reverse proxy in front of it, then set:

- `BASE_URL=https://your.domain`: secure `__Host-` cookie, HSTS, correct links in emails;
- `TRUSTED_PROXIES` to the proxy's address range, so sign-in rate limits see real client
  addresses and plain-HTTP requests are redirected to HTTPS.

## Run without Docker

```bash
cp .env.example ~/.config/amzntracker/.env      # fill in, chmod 600
python3 -m app.server                           # dashboard + scheduler (PORT, default 8090)
python3 -m app.tracker --dry-run                # one check, print the email instead of sending
python3 -m app.tracker --test-email             # send a test email
```

Keep the SQLite database on a local disk. SQLite locking doesn't work reliably over SMB/NFS shares.

## Keepa

- Page: `https://keepa.com/#!product/<code>-<ASIN>` (code 9 = amazon.es, 3 = .de, 4 = .fr, 8 = .it, 2 = .co.uk, 1 = .com).
- Chart image: `https://graph.keepa.com/pricehistory.png?asin=<ASIN>&domain=es&...`. This is not part of
  Keepa's documented API. It is loaded only when an item is opened on the dashboard.

## Limits

- Only the default offer price shown on the list is tracked (the Keepa chart shows cheaper sellers).
  There is no history from before tracking started.
- Amazon sometimes refuses automated requests with a robot-check page (often as HTTP 503), more on
  some days than others, whatever the check interval. A refused page is retried once; if it fails again
  the check fails, the dashboard shows what Amazon sent (for example "robot check page"), and after
  3 failed checks in a row an email says so.
  Keep check intervals reasonable. Reading pages automatically may conflict with Amazon's Conditions of Use;
  use this for personal, low-volume tracking.

## Licence

MIT, see [LICENSE](LICENSE).
