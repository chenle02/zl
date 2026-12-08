# Contributing to zl

Thank you for helping. Bug reports, ideas and pull requests are all welcome.

## Reporting a problem

Open an issue with the command you ran, what you expected, what happened (`zl ... 2>&1`), and
the output of `zl --version` and `python3 --version`. **Never paste your `zuliprc` or API key.**

## Working on the code

zl is one file, [`zl.py`](zl.py), standard library only. `bin/zl` runs it from a clone.

```bash
git clone https://github.com/chenle02/zl && cd zl
scripts/check.sh            # tests, completion drift, syntax checks
```

The tests start a fake Zulip server and compare each command's output with a file in
`tests/golden/`. When you change output on purpose:

```bash
ZL_UPDATE_GOLDEN=1 uv run --with pytest pytest -q tests
git diff tests/golden       # read every change: this is the review of your output
```

## House style

- **Commands follow `gh`:** `zl NOUN VERB`, one entry in the `COMMANDS` table drives dispatch,
  help and the zsh completion. A new list or view gets `--json` fields.
- **No dependencies.** If something needs a package, open an issue first.
- **Nothing irreversible without a preview.** Posting commands show what they will send and
  ask, or take `-y`; they refuse to ask when there is no terminal.
- **Never touch the user's paper clone.** Builds read from `git archive` only.
- Regenerate the completion after changing commands: `bin/zl completion zsh > completions/_zl`.

## Pull requests

Keep each PR to one change, include tests and updated goldens, and say how you checked it.
`scripts/check.sh` must pass.
