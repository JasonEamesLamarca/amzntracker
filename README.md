# amznTracker

Watches **shared Amazon wishlists**, stores every price in SQLite and emails you when something changes:
price drop or rise, unavailable, back in stock, added to or removed from the list.
It comes with a small web dashboard.

> **Status:** work in progress. The single-user version below works. A multi-user version
> (accounts by invitation, each person following their own lists) is being built.
> The Python package and container are still called `amazontracker` until the rename is done.

Not affiliated with, endorsed by or sponsored by Amazon. "Amazon" is a trademark of Amazon.com, Inc. or its affiliates.

## Features

- Dashboard: prices, change since last time, low/high, history chart (click a row), *Check now*,
  add/pause/remove lists, check interval, minimum change %, test email, recent checks, log.
- Keepa link and 12-month Keepa chart per item, including other sellers.
- Alert emails, plus an email when a list fails 3 checks in a row and when it works again.
- Python standard library only: no dependencies, no browser, no Amazon login.

## How it works

Lists must be **Shared** (or Public) in Amazon. The tracker fetches
`https://www.<site>/hz/wishlist/ls/<LIST_ID>` without signing in, and follows the
"show more" link for long lists. Checks run every 60 minutes by default, plus a random 0–5 minute
delay, with 5–15 s between lists.

| File | What it does |
| --- | --- |
| `app/wishlist.py` | Fetches and parses a wishlist page (ASIN, title, price, image). Detects CAPTCHA pages. |
| `app/tracker.py` | SQLite (`lists`, `items`, `prices`, `runs`, `settings`), change detection, emails. Also a CLI. |
| `app/server.py` | Web server + scheduler thread. `POST /api/...` needs the header `X-Requested-With: fetch`. |
| `app/static/index.html` | The dashboard (no external scripts). |
| `tests/` | Unit tests (`python3 -m unittest discover -s tests -t .`). |

## Run with Docker

```bash
cp .env.example .env      # fill in, then: chmod 600 .env
docker compose up -d --build
```

The dashboard is on `http://127.0.0.1:8090`. The built-in web server is Python's `http.server`,
which isn't hardened for direct internet exposure. If you expose the dashboard beyond your own
machine, put a TLS reverse proxy in front of it and set `DASHBOARD_PASSWORD`.

## Run without Docker

```bash
cp .env.example ~/.config/amazontracker/.env    # fill in, chmod 600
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
- Amazon may show CAPTCHAs to automated requests. If it does, the dashboard and an email say so.
  Keep check intervals reasonable. Reading pages automatically may conflict with Amazon's Conditions of Use;
  use this for personal, low-volume tracking.

## Licence

MIT, see [LICENSE](LICENSE).
