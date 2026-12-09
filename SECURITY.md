# Security policy

macro-numpad reads keystrokes from one input device and can run commands from its config,
so security reports are taken seriously.

## Reporting a vulnerability

Please **do not open a public issue**. Use GitHub's private vulnerability reporting:
go to the [Security tab](https://github.com/OliverCastleton/macro-numpad/security) and click
**Report a vulnerability**. You should get a reply within 7 days.

## Scope notes

- The config file is trusted input: `shell`, `python` and `http` actions run with your
  user's permissions by design.
- The control socket listens on `127.0.0.1` only and requires a per-run token stored in
  the user's config directory. Bypasses of that check are in scope.
- Only the latest release receives fixes.
