<p align="center">
  <img src="assets/zl.svg" width="112" height="112" alt="zl icon: a chat bubble holding a terminal prompt">
</p>

<h1 align="center">zl</h1>

<p align="center">
  <strong>Zulip from the command line, in the style of <code>gh</code>,<br>
  for research groups that discuss LaTeX papers kept in git.</strong>
</p>

<p align="center">
  <a href="LICENSE"><img alt="License: MIT" src="https://img.shields.io/badge/license-MIT-4338ca"></a>
  <img alt="Python 3.11+" src="https://img.shields.io/badge/python-3.11%2B-0e7490">
  <img alt="Dependencies: none" src="https://img.shields.io/badge/dependencies-none-0e7490">
  <a href="CONTRIBUTING.md"><img alt="Pull requests welcome" src="https://img.shields.io/badge/PRs-welcome-4338ca"></a>
</p>

```console
$ zl message list "Heat paper" -t "draft v3"
$ zl send "Heat paper" -t "draft v3" -b 'v3, line 340: is the bound uniform in t?'
$ zl circulate heat-paper -n "Closed the gap in L:moment-bound."
```

**What it does.** Read and post Zulip messages, topics and files from the terminal, with
`--json`/`--jq` for scripting. For papers, `zl circulate` builds a PDF from a git commit with
line numbers and `\label` names in the margin, plus a source zip and a latexdiff, and posts them
as a topic `draft vN`, so everyone discusses the same version and can cite an exact spot.

**Who it is for.** People comfortable with a terminal and git. Zulip's web, desktop and mobile
apps already do everything a discussion needs; zl is an extra, never a requirement.

## Contents

[Install](#install) · [Set up](#set-up) · [Everyday use](#everyday-use) ·
[Circulating a paper](#circulating-a-paper) · [Commands](#commands) ·
[Scripting](#scripting) · [Files and environment](#files-and-environment) ·
[Contributing](#contributing)

## Install

```bash
uv tool install git+https://github.com/chenle02/zl@v0.10.0   # a release (recommended)
uv tool install git+https://github.com/chenle02/zl          # or the latest main
zl --version
```

`pipx install git+https://github.com/chenle02/zl@v0.10.0` works too. Releases are listed in
[CHANGELOG.md](CHANGELOG.md); to upgrade, install the new tag with `--force`.

One Python file, standard library only, Python 3.11 or newer. Optional: `jq` for `--jq`;
`git`, `latexmk` and `latexdiff` for the `paper` commands.

Zsh completion: `zl completion zsh > ~/.zfunc/_zl` (with `~/.zfunc` in your `fpath`).

## Set up

1. In Zulip: **Personal settings › Account & privacy › API key › Download zuliprc**.
2. Save it as `~/.config/zl/zuliprc` and run `chmod 600 ~/.config/zl/zuliprc`.
3. Check: `zl auth status`.

zl acts as you: it sees exactly what you see in Zulip and posts under your name.

## Everyday use

```bash
zl channel list                                   # your channels
zl topic list "Heat paper"                        # its topics, newest first
zl message list "Heat paper" -t "draft v3"        # read a topic
zl send "Heat paper" -t "draft v3" -b "Typo on p. 3, l. 71."
zl send "Heat paper" -t "figures" -a fig2.pdf     # attach a file
zl send "Heat paper" -t "plan" -F plan.md --dry-run  # check math and lists first; posts nothing
zl channel export "Heat paper" -o discussion.md --files files
```

`zl channel export` writes the whole discussion as Markdown, topic by topic, with sender, time,
reactions and resolved topics; `--files` downloads the attachments and links them, so the copy
still works without the server. Good to keep in a paper's repo at submission.

## Circulating a paper

For whoever keeps the paper's repo. Describe the paper once in `~/.config/zl/papers.toml`
(see [`papers.example.toml`](papers.example.toml)), then:

```bash
zl paper list
zl circulate heat-paper --dry-run                 # build and preview, post nothing
zl circulate heat-paper -n "Closed the gap in L:moment-bound."
zl snapshot heat-paper -t "L:moment-bound: uniform in t?"
zl paper history heat-paper
```

`zl circulate`:

1. fetches the repo and takes the ref with `git archive` into a build folder; your clone is
   never edited, checked out or tagged;
2. compiles with line numbers and label names in the right margin (page breaks unchanged), so a
   comment can point to an exact line, or, as in a referee report, to a page, equation or lemma
   (`--no-labels`, or `labels = false` in papers.toml, leaves the label names out);
3. zips exactly the tracked files the build read, plus the `.bbl`;
4. builds a latexdiff against the last circulated version (or `--since REF`), taking the old text
   from where that version's record says it was, so moving the manuscript does not break the diff;
   a diff that still cannot be built is a note in the post, and the draft goes out without it;
5. previews, asks (or `-y`), and posts a new topic `draft vN (DATE)` with the three files (with
   `--plain`, or `post_style = "plain"` in papers.toml, the post is only the title, your note and
   the files);
6. records the version, commit, manuscript path (`main`, `paths`) and file hashes in
   `~/.local/share/zl/circulations/`.

`zl snapshot` posts a frozen PDF of today's text into an ongoing discussion without making a
new version.

## Commands

| Command | What it does |
|---|---|
| `zl auth status` | Show who zl is logged in as |
| `zl channel list` · `view` | Your channels; one channel |
| `zl channel export` | A channel's whole discussion as Markdown (with `--files`) |
| `zl topic list` | A channel's topics, newest first |
| `zl message list` · `send` | Read a channel or topic; post, with attachments |
| `zl user list` | The organization's users |
| `zl invite list` · `create` | Pending invitations (never the links); email new ones, as guests by default |
| `zl file upload` | Upload files and print their links |
| `zl paper list` · `history` | Papers zl can circulate; a paper's versions |
| `zl paper circulate` · `snapshot` | Post a new draft version; post a frozen PDF into a topic |

### Invitations

```sh
zl invite create ana@example.org bo@example.org -c "Heat paper"
```

Each address gets Zulip's invitation email. They join as **guests** in the named channels only:
a guest sees just those channels and cannot open any other. Zulip itself makes a member when no
role is given, and a member can browse and join every public channel the moment they sign up, so
`zl` asks for that explicitly: `--member`, and `--default-channels` to add the organization's
default channels too. `--dry-run` shows what would be sent; `--expires-days N` sets how long the
link works. An address with a pending invitation is refused (see `zl invite list`), and the
invitation links are never printed.

Shortcuts: `zl send`, `zl circulate`, `zl snapshot`. Every command has `--help`;
`zl help` lists topics (`exit-codes`, `json`, `auth`, `environment`).

## Scripting

Like `gh`: tab-separated output when piped, `--json FIELDS` and `--jq EXPR` on every list and
view, and documented exit codes (`0` ok, `1` error, `2` usage or cancelled, `4` not logged in,
`5` LaTeX build failed).

```bash
zl message list "Heat paper" --json id,sender,content --jq '.[] | select(.sender == "Ana")'
```

## Files and environment

| Variable | Default | Holds |
|---|---|---|
| `ZL_CONFIG` | `~/.config/zl/zuliprc` | credentials: `[api] email, key, site` |
| `ZL_PAPERS` | `~/.config/zl/papers.toml` | the papers for `zl paper` |
| `ZL_STATE` | `~/.local/share/zl/circulations` | circulation history |
| `ZL_WORK` | `~/.cache/zl/circulate` | build folders |

## Contributing

Bug reports, ideas and pull requests are welcome: see [CONTRIBUTING.md](CONTRIBUTING.md).
Tests run against a fake Zulip server, so you need no server or account to work on zl:

```bash
scripts/check.sh
```

## License

[MIT](LICENSE) © 2026 Le Chen
