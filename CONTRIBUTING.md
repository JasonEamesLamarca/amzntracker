# Contributing

Small, focused pull requests are welcome.

- Keep the runtime dependency-free: Python standard library only.
- Add or update tests in `tests/` and run `python3 -m unittest discover -s tests -t .` before opening a PR.
- Never commit real wishlist IDs, email addresses, `.env` files or databases.
- Test fixtures must be synthetic, not saved pages from real accounts.
