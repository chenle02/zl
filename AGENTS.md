# Instructions for coding agents

- `zl.py` is the whole program; `bin/zl` is a link to it. Standard library only: do not add
  dependencies.
- Every command lives in the `COMMANDS` table. Add or change commands there, then regenerate
  `completions/_zl` with `bin/zl completion zsh > completions/_zl`.
- Run `scripts/check.sh` before every commit. Golden files change only on purpose; read the
  `git diff tests/golden` before committing them.
- Tests must never reach a real Zulip server or use real credentials. Fixtures use made-up
  people and channels.
- Posting commands must keep their preview-and-confirm step and refuse without a terminal
  unless `-y` is given. Paper builds must never edit, check out or tag the user's clone.
- Never commit a `zuliprc`, an API key, a password-reset link or anyone's email address.
