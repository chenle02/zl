# zl

A command-line client for [Zulip](https://zulip.com), in the style of GitHub's `gh`, for
research groups that discuss papers on Zulip and keep the LaTeX in git.

- Read and write Zulip from the terminal: channels, topics, messages, files.
- `--json` / `--jq` on every list, tab-separated output when piped, documented exit codes.
- Circulate a paper: build the PDF from a git commit with line numbers and `\label` names in the
  margin, a source zip and a latexdiff against the last version, and post them as `draft vN`.
- Export a channel's whole discussion to Markdown, with its attached files.

One Python file, standard library only (Python 3.11+).

## Install

```bash
uv tool install git+https://github.com/chenle02/zl      # or: pipx install git+https://github.com/chenle02/zl
zl completion zsh > ~/.zfunc/_zl                           # optional zsh completion
```

Optional: `jq` for `--jq`; `latexmk`, `latexdiff` and `git` for the `paper` commands.

## Set up (once)

1. In Zulip: **Personal settings > Account & privacy > API key > Download zuliprc**.
2. Save it as `~/.config/zl/zuliprc` and run `chmod 600 ~/.config/zl/zuliprc`.
3. Check: `zl auth status`.

zl acts as you: it sees what you see in Zulip and posts under your name.

## Everyday use

```bash
zl channel list                                 # your channels
zl topic list "My paper"                        # its topics, newest first
zl message list "My paper" -t "draft v3"        # read a topic
zl send "My paper" -t "draft v3" -b 'p. 12, l. 340, L:moment-bound: should this be uniform in t?'
zl send "My paper" -t "figures" -a fig2.pdf     # attach a file
zl channel export "My paper" -o discussion.md --files files   # keep a copy of everything
zl help                                         # all commands; zl help json, zl help exit-codes
```

## Citing a circulated draft

Circulated PDFs carry line numbers and label names in the right margin, so a comment can point
to the exact place: **`v3, L:moment-bound, p. 12 l. 340`**. The `draft v3` topic holds the
PDF, the sources and the diff from v2, so everything said there refers to that version.

## Circulating a paper (for whoever keeps the repo)

Describe the paper in `~/.config/zl/papers.toml` (see `papers.example.toml`), then:

```bash
zl paper list
zl circulate my-paper --dry-run                 # build and preview only
zl circulate my-paper -n "Closed the gap in L:moment-bound."
zl snapshot my-paper -t "L:moment-bound: uniform in t?"   # frozen PDF of today's text in a topic
zl paper history my-paper
```

`zl circulate` fetches the repo and takes the ref with `git archive` into a build folder (your
clone is never edited), compiles with margin line numbers and labels, zips exactly the tracked
files the build read, builds a latexdiff against the last circulated version, previews, asks,
then posts a new topic `draft vN (DATE)` and records the version in
`~/.local/share/zl/circulations/`.

## Files and environment

| Variable | Default | |
|---|---|---|
| `ZL_CONFIG` | `~/.config/zl/zuliprc` | credentials (`[api] email, key, site`) |
| `ZL_PAPERS` | `~/.config/zl/papers.toml` | papers for `zl paper` |
| `ZL_STATE` | `~/.local/share/zl/circulations` | circulation history |
| `ZL_WORK` | `~/.cache/zl/circulate` | build folders |

## Development

```bash
uv run --with pytest pytest -q tests                      # golden tests against a fake Zulip server
ZL_UPDATE_GOLDEN=1 uv run --with pytest pytest -q tests   # after a deliberate change; read the diff
bin/zl completion zsh > completions/_zl                   # a test fails when this is stale
```

## License

MIT
