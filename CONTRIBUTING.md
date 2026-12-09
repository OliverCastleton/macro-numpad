# Contributing

Thanks for helping! Small, focused PRs are easiest to review.

1. Fork and clone, then `pip install -e .[dev]` (Python 3.10+).
2. Run the tests: `pytest`. They need no hardware: the engine uses a fake clock and the
   daemon tests use fake adapters.
3. For end-to-end testing without a device, set `backend: udp` in a config, run
   `macropad run --dry-run`, and send events with `macropad send d KP_0`.
4. Keep platform-specific code inside `src/macropad/platforms/`, and keep `engine.py` pure
   (no clock, no I/O).
5. Add or update tests for behaviour changes and a line in `CHANGELOG.md` under *Unreleased*.

Bug reports are most useful with your OS, the device (`macropad devices` output), the
relevant part of your config, and `macropad run -v` logs. **Remove anything personal**
(window titles in logs can contain document names) before posting.
