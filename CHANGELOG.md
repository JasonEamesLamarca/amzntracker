# Changelog

All notable changes to amznTracker. Versions follow [Semantic Versioning](https://semver.org/).

## [1.0.0] – 2026-12-16

First release of the multi-user version.

### Features
- Watches shared Amazon wishlists on amazon.es, .com, .co.uk, .de, .fr, .it, .nl, .se, .pl and .com.be,
  without signing in to Amazon, and stores every price in SQLite.
- Emails each person about price drops and rises, unavailable and back-in-stock items, and items added to or
  removed from their lists. Each person has their own threshold (small changes add up), an on/off switch and
  per-item muting.
- Invite-only accounts: one-time setup code for the admin, single-use invite links, password reset by email,
  admin page for users and invites.
- A list followed by several people is fetched once; at most 10 lists per person and 50 in total.
- Price history per product (site + ASIN), kept when no list has the product and restored when one adds it again.
- Dashboard: prices in each site's currency, last change, lowest/highest, sparklines, history chart, filter,
  *Check now*, recent checks, service log, light and dark mode, phone layout. Keepa link and chart where Keepa
  supports the site.
- Amazon refusals (HTTP 503/429) are retried once; after 3 failed checks in a row the list's followers and
  the admin get an email, and another when it works again.
- Versioned database migrations, with a copy of the database saved before each one.

### Security
- scrypt password hashes; random session, invite and reset tokens stored only as SHA-256; tokens in the URL
  fragment and no Referer.
- CSRF token, `X-Requested-With` and same-site `Origin` on every signed-in POST; rate limits on sign-in,
  setup code and password reset; CSP with script hashes and other security headers; `__Host-` cookie and
  HSTS behind HTTPS.
- Fixed before release: signing out left the previous user's account details, user list and service log on
  screen under the sign-in form until the page was reloaded ([#2](https://github.com/JasonEamesLamarca/amzntracker/pull/2)).
- Container: non-root user, read-only filesystem, no capabilities, `no-new-privileges`; CI checks this and
  scans the history for secrets.

### Fixed
- Prices were always shown as euros, and sites without a Keepa code linked to the amazon.es product
  ([#3](https://github.com/JasonEamesLamarca/amzntracker/pull/3)).

### Documentation
- README with screenshots, configuration reference, privacy notes and troubleshooting; security policy with a
  deployment checklist; contributing guide; issue templates
  ([#1](https://github.com/JasonEamesLamarca/amzntracker/pull/1)); Dependabot for CI actions and the base image
  ([#4](https://github.com/JasonEamesLamarca/amzntracker/pull/4)).

[1.0.0]: https://github.com/JasonEamesLamarca/amzntracker/releases/tag/v1.0.0
