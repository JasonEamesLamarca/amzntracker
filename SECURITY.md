# Security policy

## Reporting a vulnerability

Please report vulnerabilities **privately** through GitHub's
[Report a vulnerability](https://github.com/JasonEamesLamarca/amzntracker/security/advisories/new) button (Security → Advisories) on this repository.
Do not open a public issue, discussion or pull request for security problems.

Include what you found, how to reproduce it and the version or commit. You should get an
answer within a week. This is a hobby project maintained in spare time; there is no bug bounty.

Never include real secrets, `.env` files, databases, wishlist IDs or other people's email addresses in a report.
Use made-up values (`example.com`) when you need to show data.

## Supported versions

Only the latest release (currently 1.0) and the latest commit on `main` get security fixes.

## Scope

In scope: the code in this repository (`app/`), the example `Dockerfile` and `docker-compose.yml`, and the CI workflow.

Out of scope: Amazon's or Keepa's services, your reverse proxy or SMTP provider, and deployments that ignore the
checklist below (for example the built-in web server exposed directly to the internet).

## Design notes

- Invite-only accounts; passwords hashed with scrypt (N=2^17, r=8, p=1), at most two hashes at a time.
- Session, invite and reset tokens are random; only their SHA-256 is stored. Invite and reset
  tokens travel in the URL fragment and the page sends no Referer. Sessions last 30 days, invites 7 days,
  reset links one hour.
- Every signed-in POST needs the session's CSRF token, `X-Requested-With: fetch` and a same-site `Origin`.
- Sign-in, setup code and password-reset requests are rate-limited per client address and per account.
  Behind a proxy, set `TRUSTED_PROXIES` so the real client address is used.
- The one-time setup code is printed to the container log only, never to the dashboard or its service log.
- The dashboard only runs its own inline script (CSP with a script hash); all data is escaped.
- Outbound connections from the server go only to `https://www.<amazon site>` from a fixed allowlist, and to the
  configured SMTP server over TLS with certificate verification. There is no telemetry.
- The dashboard in the browser loads product images from Amazon's image servers and, for an opened item, a chart
  image from `graph.keepa.com` (allowed by the CSP `img-src https:`). No external scripts, styles or fonts.
- The container runs as an unprivileged user (uid 10001) with a read-only filesystem, no Linux capabilities and
  `no-new-privileges`; only `/data` is writable. CI checks this on every push, and scans the full git history for
  secrets with gitleaks.

## Deployment checklist

- Keep `.env` out of git and readable only by you (`chmod 600 .env`); it holds the SMTP password.
- For SMTP use an app-specific password, not your mailbox password.
- Publish the port on `127.0.0.1` only and put a TLS reverse proxy in front; set `BASE_URL=https://…` and
  `TRUSTED_PROXIES`.
- Complete the first-time setup straight away, and treat the container log as private until you have: the setup
  code in it lets whoever reaches the dashboard choose the admin password.
- Back up `/data`, and store backups and the automatic `prices.db.pre-v*` migration copies as carefully as the
  database itself: they contain every account's email, password hash and lists.
- Update by pulling `main` and rebuilding with `docker compose build --pull`, so the Python base image's
  security fixes are included too.
