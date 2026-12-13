# Changelog

All notable changes to zl are listed here. Versions follow [Semantic Versioning](https://semver.org/);
until 1.0, a minor version may change commands or output.

## [Unreleased]

## [0.10.0] - 2026-12-12

### Added

- `zl invite create EMAIL... -c CHANNEL` emails invitations. They are for guests, in the named
  channels only, unless `--member` or `--default-channels` says otherwise: Zulip's own default is
  member, and a member can join every public channel the moment they sign up. It previews and
  asks first (or `-y`; `--dry-run` sends nothing), refuses an address that already has a pending
  invitation, and prints the new invitations' ids, never their links. `--expires-days N` sets
  how long the link works.

## [0.9.0] - 2026-12-10

### Added

- Each circulation record keeps the manuscript's `main` and `paths`, and `zl paper history`
  can show them (`--json main,paths`).

### Fixed

- After the manuscript moved (a new `main` in papers.toml), `zl paper circulate` aborted while
  building the diff, because the new path is not in the last version's commit. The diff base is
  now taken from where the last version's record says the manuscript was. Records from before
  this release have no path, so zl assumes the paper has not moved; `--since REF` covers that
  case once.
- A diff that cannot be built for any other reason is a note in the post ("no diff PDF: ...");
  the draft and source zip still go out. When the manuscript is not in the diff base at all, the
  note says so in plain words.

## [0.8.0] - 2026-12-10

### Added

- `labels = false` for a paper in papers.toml: every draft and snapshot of that paper is built
  without label names in the margin (line numbers stay). `--no-labels` still does it for one post.
  A `labels` value other than true or false is refused.

## [0.7.0] - 2026-12-10

### Added

- `zl paper circulate --plain`, or `post_style = "plain"` for a paper in papers.toml: the post is
  only the title line, your note and the files, without the git line, the change count, the
  citing line or build notes (those still go to the terminal). The circulation record is
  unchanged. A `post_style` other than "full" or "plain" is refused.

### Changed

- README: a comment points to a line, or to a page, equation or lemma as in a referee report
  (the label notation was dropped in 0.6.0).

## [0.6.0] - 2026-12-10

### Changed

- The line under each posted draft or snapshot that says how to point to a spot is now in plain
  words: "Point to a spot any way you like (page, equation, lemma), or by the line numbers in the
  margin, e.g. "v14, line 340"." Before, it asked for the notation `vN, L:label, p. N l. M`. Label
  names are still printed in the margin; the line just no longer asks readers to use them.

## [0.5.0] - 2026-12-09

### Added

- `zl invite list` shows the pending invitations: email, role, when sent, expiry ("never" if
  none), who invited, and whether the invitation is reusable. It never shows an invitation link,
  in any output mode or `--json` field, because a link lets anyone join. Read only.

## [0.4.0] - 2026-12-09

### Added

- `zl channel view` shows whether new subscribers see the channel's history (`historyPublic`)
  and who may post (`canPost`): "everyone", "administrators", or the users and groups Zulip lists.
  Servers before Zulip 10 report the older posting policy instead.

## [0.3.0] - 2026-12-09

### Added

- `zl send --dry-run` renders the message through the server (`POST /api/v1/messages/render`) and
  posts and uploads nothing. It reports math that does not render and list markers shown as text
  (a sub-list indented 4 spaces under a numbered item), and exits 6 when it finds any. `--json`
  gains the fields `rendered` (the HTML) and `problems`.

## [0.2.1] - 2026-12-09

### Fixed

- `--json` with no fields now lists the fields on stderr and exits 2 (usage), on every command.
  It used to print them on stdout and exit 0, which on `zl send` read as a successful post
  although nothing was sent.

## [0.2.0] - 2026-12-08

### Added

- `latexmk_args` in `papers.toml`: extra latexmk arguments for a paper's builds (the draft and
  the latexdiff), e.g. a `-usepretex` hook its author's build uses. Must be a list of strings.

### Changed

- README: a pinned install line (`@v0.2.0`, recommended) beside the unpinned one.

## [0.1.0] - 2026-12-08

First public release.

### Added

- `zl auth status`: show who zl is logged in as, from `~/.config/zl/zuliprc`.
- `zl channel list`, `view` and `export`: list channels, view one, and export a channel's whole
  discussion as Markdown, topic by topic, with `--files` to download and link its attachments.
- `zl topic list`: a channel's topics, newest first.
- `zl message list` and `send` (shortcut `zl send`): read a channel or topic; post, with
  attachments, after a preview and confirmation (or `-y`).
- `zl user list` and `zl file upload`.
- `zl paper list`, `history`, `circulate` and `snapshot` (shortcuts `zl circulate`,
  `zl snapshot`): build a paper from a git commit with line numbers and `\label` names in the
  margin, a source zip and a latexdiff, and post them as a new topic `draft vN`; or post a
  frozen PDF into an ongoing topic. Builds read from `git archive` and never touch the clone.
- `--json FIELDS` and `--jq EXPR` on every list and view; tab-separated output when piped;
  documented exit codes (`zl help exit-codes`).
- Zsh completion (`zl completion zsh`).
- Tests against a fake Zulip server with golden files; `scripts/check.sh`.

[Unreleased]: https://github.com/chenle02/zl/compare/v0.10.0...HEAD
[0.10.0]: https://github.com/chenle02/zl/compare/v0.9.0...v0.10.0
[0.9.0]: https://github.com/chenle02/zl/compare/v0.8.0...v0.9.0
[0.8.0]: https://github.com/chenle02/zl/compare/v0.7.0...v0.8.0
[0.7.0]: https://github.com/chenle02/zl/compare/v0.6.0...v0.7.0
[0.6.0]: https://github.com/chenle02/zl/compare/v0.5.0...v0.6.0
[0.5.0]: https://github.com/chenle02/zl/compare/v0.4.0...v0.5.0
[0.4.0]: https://github.com/chenle02/zl/compare/v0.3.0...v0.4.0
[0.3.0]: https://github.com/chenle02/zl/compare/v0.2.1...v0.3.0
[0.2.1]: https://github.com/chenle02/zl/compare/v0.2.0...v0.2.1
[0.2.0]: https://github.com/chenle02/zl/compare/v0.1.0...v0.2.0
[0.1.0]: https://github.com/chenle02/zl/releases/tag/v0.1.0
