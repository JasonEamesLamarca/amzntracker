<h1 align="center">
  <img src="docs/screenshots/logo.svg" width="40" height="40" alt="" align="top">
  amznTracker
</h1>

<p align="center">
  <b>Self-hosted Amazon wishlist price tracker with email alerts.</b><br>
  Follow shared Amazon wishlists, keep every price in SQLite, and get an email when something gets cheaper.
</p>

<p align="center">
  <a href="https://github.com/JasonEamesLamarca/amzntracker/actions/workflows/ci.yml"><img src="https://github.com/JasonEamesLamarca/amzntracker/actions/workflows/ci.yml/badge.svg?branch=main" alt="CI"></a>
  <a href="LICENSE"><img src="https://img.shields.io/badge/licence-MIT-blue" alt="MIT licence"></a>
  <img src="https://img.shields.io/badge/python-3.12%20%7C%203.13%20%7C%203.15-3776AB?logo=python&logoColor=white" alt="Python 3.12 | 3.13 | 3.15">
  <img src="https://img.shields.io/badge/dependencies-none-brightgreen" alt="No dependencies">
  <img src="https://img.shields.io/badge/docker-ready-2496ED?logo=docker&logoColor=white" alt="Docker">
</p>

<p align="center">
  <picture>
    <source media="(prefers-color-scheme: dark)" srcset="docs/screenshots/dashboard-dark.png">
    <img src="docs/screenshots/dashboard.png" alt="amznTracker dashboard: three wishlists with current price, last change, low, high and a price sparkline per product" width="900">
  </picture>
</p>

amznTracker watches **shared Amazon wishlists** for you and your family or friends. It checks them every hour,
stores every price in a SQLite database and emails each person when something changes: **price drop or rise,
out of stock, back in stock, added to or removed from the list**. A small web dashboard shows the price history
of every product.

It is a single Python program with **no dependencies** (standard library only), no browser automation and no
Amazon login. It runs in a hardened Docker container behind your own reverse proxy.

> Not affiliated with, endorsed by or sponsored by Amazon. "Amazon" is a trademark of Amazon.com, Inc. or its
> affiliates. This is a hobby project for personal, low-volume use; read [Limits](#limits) before you run it.

## Contents

- [Features](#features)
- [Screenshots](#screenshots)
- [Quick start (Docker)](#quick-start-docker)
- [First start and accounts](#first-start-and-accounts)
- [Configuration](#configuration)
- [Exposing it to the internet](#exposing-it-to-the-internet)
- [Run without Docker](#run-without-docker)
- [Backups and upgrades](#backups-and-upgrades)
- [How it works](#how-it-works)
- [Privacy: what leaves your server](#privacy-what-leaves-your-server)
- [Troubleshooting](#troubleshooting)
- [Limits](#limits)
- [Releases](#releases) · [Security](#security) · [Contributing](#contributing) · [Licence](#licence)

## Features

- **Price-drop alerts by email** for each person, with their own threshold (small changes add up), an on/off
  switch and muting of single items.
- **Dashboard**: current price, last change, lowest/highest seen, a sparkline per product and a full price
  history chart when you click a row. Filter by name or ASIN, *Check now*, light and dark mode, works on phones.
- **Shared lists for several people**: invite-only accounts; each person follows their own lists, and a list
  followed by several people is fetched only once.
- **History per product**: price history belongs to the product (per Amazon site), not to a list. It is kept
  when no list has the product any more and comes back when any list adds it again.
- **Prices in each site's currency** (€, $, £, kr, zł) on the dashboard and in emails.
- **Keepa link and 12-month Keepa chart** per item, including other sellers' offers.
- **Problem emails**: when a list fails 3 checks in a row, its followers and the admin are told, and told again
  when it recovers.
- **Gentle with Amazon**: hourly checks by default (the admin can choose 15–1440 minutes on the dashboard) with random delays, at most 10 lists per person and 50 in total.
- **Small and auditable**: about 1,800 lines of Python plus one HTML file, 117 unit tests, CI with a hardened
  container smoke test and a secret scan.

## Screenshots

| Price history of one product | Admin: account, invites and users |
| --- | --- |
| [![Expanded item with a step chart of its price over six weeks, lowest and highest price, and links to Amazon and Keepa](docs/screenshots/item-history.png)](docs/screenshots/item-history.png) | [![Account settings with alert threshold, invite links and the user list](docs/screenshots/settings-admin.png)](docs/screenshots/settings-admin.png) |

| On a phone | Sign-in |
| --- | --- |
| [![Dashboard on a narrow phone screen](docs/screenshots/mobile.png)](docs/screenshots/mobile.png) | [![Sign-in page](docs/screenshots/signin.png)](docs/screenshots/signin.png) |

<sub>All screenshots come from a local demo instance with invented products, lists and people
(`example.com` addresses). The Keepa chart is hidden in them because it is a third-party image.</sub>

## Quick start (Docker)

You need Docker with the Compose plugin, and an SMTP account to send email (for example a Gmail App Password).

```bash
git clone https://github.com/JasonEamesLamarca/amzntracker.git
cd amzntracker
cp .env.example .env && chmod 600 .env    # then fill in SMTP_*, MAIL_FROM, MAIL_TO, BASE_URL
docker compose up -d --build
docker logs amzntracker 2>&1 | grep "SETUP CODE"
```

Open `http://127.0.0.1:8090`, enter the setup code and choose the admin password. The example
[`docker-compose.yml`](docker-compose.yml) binds to `127.0.0.1` only, runs as a non-root user with a read-only
filesystem and no Linux capabilities, and keeps the database in the `amzntracker-data` volume.

It sets `TZ: Europe/Madrid`; change it to your own time zone, because the dashboard and emails show times in it.

## First start and accounts

1. On first start the service prints a one-time **setup code** to its log
   (`docker logs amzntracker 2>&1 | grep "SETUP CODE"`). It is never shown on the dashboard.
2. Open the dashboard, enter the code and choose the admin password (12+ characters).
   The admin's email is `ADMIN_EMAIL` (or `MAIL_TO`) unless you change it on that form.
3. Invite people from the **Invites** card. Each link works once, for 7 days; send it yourself.
   There is no open sign-up.
4. Everyone adds the wishlists they want to follow under **Lists**. A list must be **Shared** (or Public) in
   Amazon (change it in the list's privacy settings), then paste the list's URL.
5. Forgotten passwords: "Forgot password?" emails a one-hour link (needs SMTP and `BASE_URL`).

Sessions last 30 days. Sign-in, setup code and password-reset attempts are rate-limited.

## Configuration

Settings are read from environment variables, or from an env file (`~/.config/amzntracker/.env` by default, or the
path in `ENV_FILE`). Start from [`.env.example`](.env.example); keep the file `chmod 600`, as it holds your SMTP password.

| Variable | Default | What it does |
| --- | --- | --- |
| `SMTP_HOST` | `smtp.gmail.com` | SMTP server. Connects with implicit TLS (SMTPS), certificate checked. |
| `SMTP_PORT` | `465` | SMTPS port. STARTTLS on port 587 is **not** supported. |
| `SMTP_USER`, `SMTP_PASSWORD` | – | SMTP login. For Gmail use an [App Password](https://myaccount.google.com/apppasswords), not your normal password. |
| `MAIL_FROM` | `SMTP_USER` | Sender, e.g. `amznTracker <sender@example.com>`. |
| `MAIL_TO` | `SMTP_USER` | Admin's email if `ADMIN_EMAIL` isn't set. Alerts go to each account's own email. |
| `ADMIN_EMAIL` | `MAIL_TO` | Email of the admin account created on first start. |
| `BASE_URL` | – | Public address of the dashboard. Used in emails, invite and reset links; with `https://` the session cookie is `Secure` (`__Host-`) and HSTS is sent. `DASHBOARD_URL` is an older name for it. |
| `TRUSTED_PROXIES` | – | Comma-separated CIDRs of reverse proxies whose `X-Forwarded-For`/`-Proto` headers are trusted. Leave empty when nothing sits in front of the app. |
| `AMAZON_SITE` | `amazon.es` | Site for list IDs given without a URL. Full URLs carry their own site. |
| `WISHLISTS` | – | Optional comma-separated list URLs or IDs the admin follows from the start. |
| `MIN_CHANGE_PCT` | `0` | Starting alert threshold when upgrading a single-user database; afterwards each person sets their own. |
| `DB_PATH` | `~/.local/share/amzntracker/prices.db` | SQLite database. Must be on a local disk (`/data/prices.db` in the container). |
| `PORT` | `8090` | Port of the web server. |
| `BIND` | `0.0.0.0` | Address the web server listens on. Outside Docker, set `127.0.0.1` unless you mean to expose it. Leave it unset in Docker (use the `ports:` line instead). |
| `DRY_RUN` | – | `1` = log alert emails instead of sending them. |
| `ENV_FILE` | `~/.config/amzntracker/.env` | Path of the env file (`/nonexistent` in the container: use `env_file:`). |

Supported Amazon sites: `amazon.es`, `.com`, `.co.uk`, `.de`, `.fr`, `.it`, `.nl`, `.se`, `.pl` and `.com.be`.
The tracker only ever contacts the site of each list, from this fixed allowlist.

## Exposing it to the internet

The built-in web server is Python's `http.server`, which isn't hardened for direct internet exposure.
Keep the container bound to `127.0.0.1` and put a TLS reverse proxy (nginx, Caddy, Traefik…) in front of it, then set:

- `BASE_URL=https://your.domain`: secure `__Host-` cookie, HSTS, correct links in emails;
- `TRUSTED_PROXIES` to the proxy's address range, so sign-in rate limits see real client
  addresses and plain-HTTP requests are redirected to HTTPS.

`GET /healthz` returns `{"ok": true}` without signing in, for health checks; every other API call needs a session.

## Run without Docker

Python 3.12 or newer, nothing to install.

```bash
mkdir -p ~/.config/amzntracker
cp .env.example ~/.config/amzntracker/.env && chmod 600 ~/.config/amzntracker/.env   # fill in
BIND=127.0.0.1 python3 -m app.server            # dashboard + scheduler on http://127.0.0.1:8090
python3 -m app.tracker --dry-run                # one check now, print the emails instead of sending
python3 -m app.tracker --test-email             # send a test email
```

Keep the SQLite database on a local disk. SQLite locking doesn't work reliably over SMB/NFS shares.

## Backups and upgrades

- **Back up** the database (the `/data` volume) while the service runs, with SQLite's online backup, for example
  `docker exec amzntracker python -c "import sqlite3; s=sqlite3.connect('/data/prices.db'); d=sqlite3.connect('/data/backup.db'); s.backup(d)"`,
  then copy `/data/backup.db` out with `docker cp`. Copying `prices.db` alone while it is in use can give a broken copy.
- **Upgrade**: `git pull && docker compose build --pull && docker compose up -d` (`--pull` also fetches a
  patched Python base image). The schema is versioned; before migrating a database
  that has data, the tracker saves a copy next to it as `prices.db.pre-v<N>-<date>-<time>`.
  Delete old copies yourself when you no longer need them; they contain everyone's email and lists.

## How it works

The tracker fetches `https://www.<site>/hz/wishlist/ls/<LIST_ID>` without signing in and follows the "show more"
link for long lists. Checks run every 60 minutes by default, plus a random 0–5 minute delay, with 5–15 s between lists.
If Amazon refuses a page (HTTP 503 or 429, usually its robot check), the tracker waits 1–2 minutes and tries once
more before counting the check as failed.

| File | What it does |
| --- | --- |
| `app/wishlist.py` | Fetches and parses a wishlist page (ASIN, title, price, image). Detects robot-check pages, retries a refused page once, and describes unexpected pages for the logs. |
| `app/tracker.py` | SQLite (`lists`, `items`, `prices` keyed by site + ASIN, `runs`, `settings`), versioned migrations (a copy of the database is saved first), change detection, emails. Also a CLI. |
| `app/auth.py` | Accounts: scrypt passwords, sessions, invites, password resets, sign-in rate limits. |
| `app/server.py` | Web server + scheduler thread. Session cookie, CSRF token, Origin check, proxy/HTTPS handling. |
| `app/static/index.html` | The dashboard (no external scripts). |
| `tests/` | Unit tests (`python3 -m unittest discover -s tests -t .`), with synthetic pages only. |

## Privacy: what leaves your server

- **The server** connects only to the Amazon site of each list (from the allowlist above) and to your SMTP server.
  No telemetry, no analytics, no update checks.
- **The dashboard in your browser** loads product thumbnails from Amazon's image servers, and, when you open an item,
  a price chart image from `graph.keepa.com`. Those services see your IP address and the product being viewed.
  The dashboard itself loads no external scripts, fonts or styles.
- **Stored data**: each person's email, display name, password hash (scrypt), followed lists, alert settings and
  the price history. The admin sees every account's email, name, list count and when they were last seen.

## Troubleshooting

| Symptom | What to check |
| --- | --- |
| "Blocked by Amazon (CAPTCHA)" or "robot check page" on a list | Normal now and then; the next check usually works. After 3 failures in a row you get an email. Don't lower the check interval to compensate. |
| "No items found on the page (is the list still shared?)" | The list was made private or deleted, or Amazon changed its page. Open the list URL in a private browser window. |
| No setup code in the log | It is only printed while the admin has no password. Search the whole log: `docker logs amzntracker 2>&1 \| grep "SETUP CODE"`. |
| Emails don't arrive | Use *Send test email* on the dashboard and read the log. Gmail needs an App Password; port 587/STARTTLS isn't supported. |
| "cross-site request refused" (HTTP 403) behind a proxy | The browser's Origin must match `BASE_URL` exactly: set it to the public `https://` address (scheme, host and port, no path). Also set `TRUSTED_PROXIES` to the proxy's range. |

## Limits

- Only the default offer price shown on the list is tracked (the Keepa chart shows cheaper sellers).
  There is no history from before tracking started.
- The Keepa link and chart are available for `.com`, `.co.uk`, `.de`, `.fr`, `.it` and `.es` only; lists on other
  sites have no Keepa link.
- Amazon sometimes refuses automated requests with a robot-check page (often as HTTP 503), more on
  some days than others, whatever the check interval. A refused page is retried once; if it fails again
  the check fails, the dashboard shows what Amazon sent, and after 3 failed checks in a row an email says so.
- Reading pages automatically may conflict with Amazon's Conditions of Use. Keep check intervals reasonable and
  use this for personal, low-volume tracking.

## Releases

See the [changelog](CHANGELOG.md) and the [GitHub releases](https://github.com/JasonEamesLamarca/amzntracker/releases).
The running version is printed at startup: `docker logs amzntracker 2>&1 | grep "amznTracker 1"`.

## Security

Please report vulnerabilities privately, as described in [SECURITY.md](SECURITY.md), which also summarises the
security design (scrypt, hashed tokens, CSRF, CSP, rate limits, hardened container).

## Contributing

Small, focused pull requests are welcome; see [CONTRIBUTING.md](CONTRIBUTING.md).

## Licence

MIT, see [LICENSE](LICENSE).
