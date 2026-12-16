# Contributing

Small, focused pull requests are welcome. For anything larger, open an issue first so we can agree on the approach.

## Development setup

Python 3.12 or newer; there is nothing to install.

```bash
git clone https://github.com/JasonEamesLamarca/amzntracker.git
cd amzntracker
python3 -m unittest discover -s tests -t .          # all tests, no network needed
```

To try the dashboard locally without sending email, point it at a throwaway database:

```bash
DB_PATH=/tmp/amzntracker-dev.db ENV_FILE=/nonexistent DRY_RUN=1 BIND=127.0.0.1 python3 -m app.server
```

The setup code is printed to the terminal. Note that adding a real list makes the tracker fetch it from Amazon.

## Rules

- Keep the runtime dependency-free: Python standard library only, and no external scripts, fonts or styles in
  the dashboard (its CSP would block them anyway).
- Add or update tests in `tests/` and run `python3 -m unittest discover -s tests -t .` before opening a PR.
  CI also builds the container, starts it hardened and smoke-tests it.
- Keep the dashboard's code in plain `<script>` blocks without attributes in `app/static/index.html`: the server
  computes their CSP hashes at startup, so any other script (inline handlers, `src=`, `eval`) is blocked.
- Update `README.md`, `.env.example` and `SECURITY.md` when you add or change a setting or behaviour.

## Privacy and secrets

- Never commit real wishlist IDs, email addresses, `.env` files, databases or logs.
- Test fixtures must be synthetic, not saved pages from real accounts.
- Screenshots must come from a demo instance with invented data (`example.com` addresses), never from a real one.
- Security problems: follow [SECURITY.md](SECURITY.md), not a public issue or PR.
