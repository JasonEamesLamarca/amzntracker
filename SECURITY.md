# Security policy

Please report vulnerabilities **privately** through GitHub's
"Report a vulnerability" button (Security → Advisories) on this repository.
Do not open a public issue for security problems.

Include what you found, how to reproduce it and the version or commit. You should get an
answer within a week. This is a hobby project maintained in spare time.

Supported: the latest release on `main` only.

## Design notes

- Invite-only accounts; passwords hashed with scrypt (N=2^17, r=8, p=1), at most two hashes at a time.
- Session, invite and reset tokens are random; only their SHA-256 is stored. Invite and reset
  tokens travel in the URL fragment and the page sends no Referer.
- Every signed-in POST needs the session's CSRF token, `X-Requested-With: fetch` and a same-site `Origin`.
- Sign-in, setup code and password-reset requests are rate-limited per client address and per account.
  Behind a proxy, set `TRUSTED_PROXIES` so the real client address is used.
- The dashboard only runs its own inline script (CSP with a script hash); all data is escaped.
- The only outbound requests go to `https://www.<amazon site>` from a fixed allowlist.
- The container runs as an unprivileged user with a read-only filesystem; only `/data` is writable.
