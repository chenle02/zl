"""Golden-output tests for zl against a fake Zulip server.

Each case pins exit code, stdout and stderr in tests/golden/<name>.txt.
Regenerate deliberately with ZL_UPDATE_GOLDEN=1 and read the diff before committing.
"""
from __future__ import annotations

import json
import os
import re
import shutil
import subprocess
import threading
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from urllib.parse import parse_qs, urlparse

import pytest

ROOT = Path(__file__).resolve().parent.parent
ZL = ROOT / "bin" / "zl"
GOLDEN = ROOT / "tests" / "golden"
NOW = "2026-12-08T10:00:00+00:00"

SUBS = [
    # Permission fields as Zulip 13.3 sends them: a system group id, or an unnamed group.
    {"stream_id": 11, "name": "Heat paper", "description": "Private channel of heat-paper.",
     "invite_only": True, "folder_id": 1, "history_public_to_subscribers": True,
     "can_send_message_group": 15, "stream_post_policy": 1},
    # an older server: stream_post_policy only
    {"stream_id": 2, "name": "general", "description": "Everyone", "invite_only": False, "folder_id": None,
     "history_public_to_subscribers": True, "stream_post_policy": 2},
    {"stream_id": 20, "name": "zl test", "description": "Sandbox", "invite_only": True, "folder_id": None,
     "history_public_to_subscribers": False,
     "can_send_message_group": {"direct_members": [8], "direct_subgroups": [11]}},
]
USER_GROUPS = [{"id": 11, "name": "role:administrators", "is_system_group": True},
               {"id": 15, "name": "role:everyone", "is_system_group": True}]
USERS = [
    {"user_id": 8, "full_name": "Le Chen", "email": "user8@x", "delivery_email": "le@example.org",
     "role": 100, "is_bot": False, "is_active": True},
    {"user_id": 13, "full_name": "Group bot (AI)", "email": "lab-bot@x", "role": 400,
     "is_bot": True, "is_active": True},
]
MESSAGES = [
    {"id": 101, "sender_full_name": "Le Chen", "sender_email": "user8@x", "display_recipient": "zl test",
     "subject": "status", "timestamp": 1796716800, "content": "Week of Dec 8:\nproved L:moment-bound"},
    {"id": 102, "sender_full_name": "Ana", "sender_email": "user11@x", "display_recipient": "zl test",
     "subject": "draft v1", "timestamp": 1796720400, "content": "p. 3, l. 71: typo"},
    {"id": 103, "sender_full_name": "Le Chen", "sender_email": "user8@x", "display_recipient": "zl test",
     "subject": "\u2714 status", "timestamp": 1796724000,
     "content": "DECISION: keep the uniform bound.\n[notes.pdf](/user_uploads/2/ab/notes.pdf)",
     "reactions": [{"emoji_name": "check", "user_id": 8}]},
]
# Invitations as Zulip 13.3 lists them. A reusable invitation carries its link; the
# single-use one is given a link too, so no output mode can pass one through unnoticed.
INVITE_SECRET = "SECRETINVITEKEY"
INVITES = [
    {"id": 2, "email": "ana@example.org", "invited": 1796716800, "expiry_date": 1797321600,
     "invited_as": 600, "invited_by_user_id": 8, "is_multiuse": False,
     "notify_referrer_on_join": True, "link_url": f"https://zulip.example/join/{INVITE_SECRET}a/"},
    {"id": 3, "invited": 1796720400, "expiry_date": None, "invited_as": 400,
     "invited_by_user_id": 8, "is_multiuse": True, "stream_ids": [20],
     "link_url": f"https://zulip.example/join/{INVITE_SECRET}b/"},
]
FILES = {"2/ab/notes.pdf": b"%PDF-1.4 fixture notes"}


# HTML the real server (Zulip 13.3) returned from messages/render for these inputs, 2026-12-09.
RENDERED = {
    "Comment on $$x^2$$": '<p>Comment on <span class="katex">x2</span></p>',
    "1. First\n    - sub a\n2. Inline $$\\frac{1}{$$":
        '<ol>\n<li>\n<p>First</p>\n<p>- sub a</p>\n</li>\n<li>\n<p>Inline '
        '<span class="tex-error">$$\\frac{1}{$$</span></p>\n</li>\n</ol>',
    "1. First\n   - sub a\n2. Second":
        "<ol>\n<li>\n<p>First</p>\n<ul>\n<li>sub a</li>\n</ul>\n</li>\n<li>\n<p>Second</p>\n</li>\n</ol>",
}


class Fake(BaseHTTPRequestHandler):
    posts: list = []
    invites: list = []  # made by invite create; tests that add some clear them again
    uploads: list = []
    renders: list = []

    def log_message(self, *a):  # quiet
        pass

    def reply(self, obj, code=200):
        body = json.dumps(obj).encode()
        self.send_response(code)
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)

    def authed(self):
        import base64
        h = self.headers.get("Authorization", "")
        ok = h == "Basic " + base64.b64encode(b"lab-bot@x:good").decode()
        if not ok:
            self.reply({"result": "error", "msg": "Invalid API key"}, 401)
        return ok

    def do_GET(self):
        if self.path.startswith("/user_uploads/temporary/"):  # short-lived URL: no auth header
            data = FILES[self.path[len("/user_uploads/temporary/"):]]
            self.send_response(200)
            self.send_header("Content-Length", str(len(data)))
            self.end_headers()
            self.wfile.write(data)
            return
        if not self.authed():
            return
        u = urlparse(self.path)
        q = {k: v[0] for k, v in parse_qs(u.query).items()}
        p = u.path.removeprefix("/api/v1/")
        if p == "users/me":
            return self.reply({"result": "success", "user_id": 13, "email": "lab-bot@x",
                               "full_name": "Group bot (AI)", "role": 400, "is_bot": True})
        if p == "users/me/subscriptions":
            return self.reply({"result": "success", "subscriptions": SUBS})
        if p == "channel_folders":
            return self.reply({"result": "success", "channel_folders": [{"id": 1, "name": "Papers"}]})
        if m := re.fullmatch(r"streams/(\d+)/members", p):
            return self.reply({"result": "success", "subscribers": [8, 11, 13]})
        if m := re.fullmatch(r"users/me/(\d+)/topics", p):
            return self.reply({"result": "success", "topics": [{"name": "draft v1", "max_id": 102},
                                                               {"name": "status", "max_id": 101}]})
        if p == "messages":
            narrow = json.loads(q["narrow"])
            msgs = [m for m in MESSAGES if m["display_recipient"] == narrow[0]["operand"]]
            if len(narrow) > 1:
                msgs = [m for m in msgs if m["subject"] == narrow[1]["operand"]]
            if q["anchor"] == "newest":
                return self.reply({"result": "success", "messages": msgs[-int(q["num_before"]):]})
            # forward paging; pages of 2 here so the client's loop is exercised
            start = 0 if q["anchor"] == "oldest" else int(q["anchor"])
            after = [m for m in msgs if m["id"] > start or (q["anchor"] == "oldest")]
            page = after[:2]
            return self.reply({"result": "success", "messages": page, "found_newest": len(after) <= 2})
        if p.startswith("user_uploads/"):
            return self.reply({"result": "success", "url": "/user_uploads/temporary/" + p[len("user_uploads/"):]})
        if p == "user_groups":
            return self.reply({"result": "success", "user_groups": USER_GROUPS})
        if p == "users":
            return self.reply({"result": "success", "members": USERS})
        if p == "invites":
            return self.reply({"result": "success", "invites": INVITES + Fake.invites})
        if p == "_posts":
            return self.reply({"result": "success", "posts": Fake.posts, "uploads": Fake.uploads})
        self.reply({"result": "error", "msg": f"no route {p}"}, 404)

    def do_POST(self):
        if not self.authed():
            return
        p = urlparse(self.path).path.removeprefix("/api/v1/")
        n = int(self.headers.get("Content-Length", 0))
        raw = self.rfile.read(n)
        if p == "user_uploads":
            name = re.search(rb'filename="([^"]+)"', raw).group(1).decode()
            Fake.uploads.append(name)
            return self.reply({"result": "success", "url": f"/user_uploads/2/ab/{name}", "filename": name})
        if p == "messages/render":
            content = parse_qs(raw.decode())["content"][0]
            Fake.renders.append(content)
            return self.reply({"result": "success", "rendered": RENDERED[content]})
        if p == "invites":
            form = {k: v[0] for k, v in parse_qs(raw.decode()).items()}
            for e in form["invitee_emails"].split(","):
                Fake.invites.append({"id": 50 + len(Fake.invites), "email": e, "invited": 1796716800,
                                     "expiry_date": 1797321600, "invited_as": json.loads(form["invite_as"]),
                                     "invited_by_user_id": 13, "is_multiuse": False, "form": form,
                                     "link_url": f"https://zulip.example/join/{INVITE_SECRET}c/"})
            return self.reply({"result": "success"})
        if p == "messages":
            form = {k: v[0] for k, v in parse_qs(raw.decode()).items()}
            Fake.posts.append(form)
            return self.reply({"result": "success", "id": 200 + len(Fake.posts)})
        self.reply({"result": "error", "msg": f"no route {p}"}, 404)


@pytest.fixture(scope="module")
def world(tmp_path_factory):
    tmp = tmp_path_factory.mktemp("zl")
    srv = ThreadingHTTPServer(("127.0.0.1", 0), Fake)
    threading.Thread(target=srv.serve_forever, daemon=True).start()
    site = f"http://127.0.0.1:{srv.server_address[1]}"
    (tmp / "zuliprc").write_text(f"[api]\nemail=lab-bot@x\nkey=good\nsite={site}\n")
    (tmp / "badrc").write_text(f"[api]\nemail=lab-bot@x\nkey=bad\nsite={site}\n")
    repo = tmp / "paper"
    make_paper_repo(repo)
    (tmp / "papers.toml").write_text(
        f'[paper.demo]\ntitle = "Demo paper"\nrepo = "{repo}"\nmain = "demo.tex"\n'
        f'channel = "zl test"\nref = "master"\n'
        f'[paper.nested]\nrepo = "{repo}"\nmain = "notes/nested.tex"\nchannel = "zl test"\nref = "master"\n'
        f'[paper.rootrun]\nrepo = "{repo}"\nmain = "notes/rootrun.tex"\nrundir = "."\nchannel = "zl test"\n'
        f'ref = "master"\n'
        f'[paper.dupbib]\nrepo = "{repo}"\nmain = "dup/dup.tex"\nchannel = "zl test"\nref = "master"\n')
    (tmp / "state").mkdir()
    (tmp / "state" / "old.json").write_text("[]\n")
    env = dict(os.environ, ZL_CONFIG=str(tmp / "zuliprc"), ZL_PAPERS=str(tmp / "papers.toml"),
               ZL_STATE=str(tmp / "state"), ZL_WORK=str(tmp / "work"), ZL_NOW=NOW, TZ="UTC")
    env.pop("ZL_FORCE_TTY", None)
    yield {"tmp": tmp, "env": env, "site": site}
    srv.shutdown()


def make_paper_repo(repo: Path) -> None:
    repo.mkdir()
    genv = dict(os.environ, GIT_AUTHOR_NAME="T", GIT_AUTHOR_EMAIL="t@x", GIT_COMMITTER_NAME="T",
                GIT_COMMITTER_EMAIL="t@x", GIT_AUTHOR_DATE="2026-12-01T00:00:00Z",
                GIT_COMMITTER_DATE="2026-12-01T00:00:00Z")
    run = lambda *a: subprocess.run(["git", "-C", str(repo), *a], env=genv, check=True, capture_output=True)
    run("init", "-q", "-b", "master")
    (repo / "sec.tex").write_text("\\section{Main}\\label{S:main}\nWe prove Lemma~\\ref{L:a}.\n")
    (repo / "demo.tex").write_text(
        "\\documentclass{article}\n\\newcommand{\\gone}[1]{#1}\n\\usepackage{amsmath}\n\\begin{document}\n"
        "\\input{sec}\n\\begin{equation}\\label{L:a} u = \\gone{1} \\end{equation}\nOld sentence.\n\\end{document}\n")
    (repo / "notes.md").write_text("not part of the build\n")
    (repo / "notes").mkdir()
    (repo / "notes" / "part.tex").write_text("A part read relative to the notes folder.\n")
    (repo / "notes" / "nested.tex").write_text(
        "\\documentclass{article}\n\\begin{document}\n\\input{part}\n\\end{document}\n")
    (repo / "dup").mkdir()
    entry = "@article{a:26:x, author={A}, title={X}, journal={J}, year={2026}}\n"
    (repo / "dup" / "refs.bib").write_text(entry + entry)  # a repeated entry: BibTeX complains
    (repo / "dup" / "dup.tex").write_text(
        "\\documentclass{article}\n\\begin{document}\nSee \\cite{a:26:x}.\n"
        "\\bibliographystyle{plain}\n\\bibliography{refs}\n\\end{document}\n")
    (repo / "notes" / "rootrun.tex").write_text(
        "\\documentclass{article}\n\\begin{document}\n\\input{notes/part}\n\\end{document}\n")
    run("add", ".")
    run("commit", "-q", "-m", "v1")
    (repo / "demo.tex").write_text(
        "\\documentclass{article}\n\\usepackage{amsmath}\n\\begin{document}\n"
        "\\input{sec}\n\\begin{equation}\\label{L:a} u = 2 \\end{equation}\nNew sentence.\n\\end{document}\n")
    run("commit", "-q", "-am", "v2")


def norm(text: str, world) -> str:
    text = text.replace(str(world["tmp"]), "<TMP>").replace(world["site"], "<SITE>")
    text = re.sub(r"\(\d[\d,]* bytes\)", "(<bytes>)", text)
    text = re.sub(r'"(size|sha256)": ("?)[0-9a-f]+\2', r'"\1": "<x>"', text)
    return text


def check(name: str, world, *argv: str, env_extra: dict | None = None, stdin: str = "") -> str:
    env = dict(world["env"], **(env_extra or {}))
    r = subprocess.run([str(ZL), *argv], env=env, capture_output=True, text=True, input=stdin, timeout=300)
    got = f"$ zl {' '.join(argv)}\nexit: {r.returncode}\n--- stdout\n{r.stdout}--- stderr\n{r.stderr}"
    got = norm(got, world)
    path = GOLDEN / f"{name}.txt"
    if os.environ.get("ZL_UPDATE_GOLDEN") == "1" or not path.exists():
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(got)
    assert got == path.read_text(), f"golden mismatch: {name}"
    return r.stdout


CASES = [
    ("overview", []),
    ("overview-help", ["--help"]),
    ("version", ["--version"]),
    ("noun-paper", ["paper"]),
    ("unknown-noun", ["pr"]),
    ("unknown-verb", ["channel", "delete"]),
    ("help-exit-codes", ["help", "exit-codes"]),
    ("help-json", ["help", "json"]),
    ("help-unknown", ["help", "nope"]),
    ("verb-help", ["message", "send", "--help"]),
    ("auth-status", ["auth", "status"]),
    ("auth-status-json", ["auth", "status", "--json", "name,role,bot"]),
    ("channel-list", ["channel", "list"]),
    ("channel-list-json", ["channel", "list", "--json", "name,private"]),
    ("channel-list-jq", ["channel", "list", "--json", "name,private", "--jq", ".[] | select(.private) | .name"]),
    ("channel-list-json-fields", ["channel", "list", "--json"]),
    ("channel-list-bad-field", ["channel", "list", "--json", "nope"]),
    ("channel-list-jq-alone", ["channel", "list", "--jq", "."]),
    ("channel-view", ["channel", "view", "zl test"]),
    ("channel-view-missing", ["channel", "view", "nope"]),
    ("channel-view-system-group", ["channel", "view", "Heat paper"]),
    ("channel-view-old-post-policy", ["channel", "view", "general", "--json", "name,historyPublic,canPost"]),
    ("topic-list", ["topic", "list", "zl test"]),
    ("message-list", ["message", "list", "zl test"]),
    ("message-list-topic-json", ["message", "list", "zl test", "-t", "draft v1", "--json", "id,sender,content"]),
    ("message-send-nobody", ["message", "send", "zl test", "-t", "x"]),
    ("message-send-missing-topic", ["message", "send", "zl test", "-b", "hi"]),
    ("user-list", ["user", "list"]),
    ("invite-list", ["invite", "list"]),
    ("invite-list-json", ["invite", "list", "--json", "id,email,role,expires,reusable"]),
    ("paper-list-empty", ["paper", "list", "--json", "alias,lastVersion"]),
    ("paper-unknown", ["paper", "history", "nope"]),
]


@pytest.mark.parametrize("name,argv", CASES, ids=[c[0] for c in CASES])
def test_golden(world, name, argv):
    check(name, world, *argv)


def test_terminal_format(world):
    check("channel-list-tty", world, "channel", "list", env_extra={"ZL_FORCE_TTY": "1"})


def test_missing_config(world):
    check("auth-missing-config", world, "auth", "status", env_extra={"ZL_CONFIG": str(world["tmp"] / "none")})


def test_bad_key_exits_4(world):
    check("auth-bad-key", world, "auth", "status", env_extra={"ZL_CONFIG": str(world["tmp"] / "badrc")})


def test_send_with_attachment(world):
    f = world["tmp"] / "notes.pdf"
    f.write_bytes(b"%PDF-1.4 fake")
    check("message-send", world, "send", "zl test", "-t", "draft v1", "-b", "Comment on $$\\int u$$", "-a", str(f),
          "--json", "id,channel,topic")
    posts = posts_of(world)
    assert posts["posts"][-1]["content"].endswith("[notes.pdf](/user_uploads/2/ab/notes.pdf)")
    assert posts["posts"][-1]["topic"] == "draft v1"


def test_file_upload(world):
    f = world["tmp"] / "a.txt"
    f.write_text("hello\n")
    check("file-upload", world, "file", "upload", str(f), "--json", "name,url,size")


def posts_of(world) -> dict:
    import base64
    import urllib.request
    req = urllib.request.Request(world["site"] + "/api/v1/_posts")
    req.add_header("Authorization", "Basic " + base64.b64encode(b"lab-bot@x:good").decode())
    return json.loads(urllib.request.urlopen(req).read())


needs_tex = pytest.mark.skipif(not (shutil.which("latexmk") and shutil.which("latexdiff")),
                               reason="needs latexmk and latexdiff")


@needs_tex
def test_circulate_flow(world):
    # Not on a terminal and no --yes: refuses, posts nothing.
    before = len(posts_of(world)["posts"])
    check("circulate-refuses-without-yes", world, "paper", "circulate", "demo", "--no-fetch", "--ref", "master~1")
    assert len(posts_of(world)["posts"]) == before
    # v1: first circulation, no diff
    check("circulate-v1", world, "circulate", "demo", "--no-fetch", "--ref", "master~1", "-y",
          "--note", "First draft for discussion.")
    post = posts_of(world)["posts"][-1]
    assert post["to"] == "zl test" and post["topic"] == "draft v1 (2026-12-08)"
    assert "[demo-v1.pdf]" in post["content"] and "[demo-v1-source.zip]" in post["content"]
    # v2: diffs against v1 automatically; the old-only macro \gone must not break the diff
    check("circulate-v2", world, "circulate", "demo", "--no-fetch", "-y", "--json", "version,since,posted,topic")
    post = posts_of(world)["posts"][-1]
    assert "[demo-v2-diff-v1.pdf]" in post["content"]
    assert "Changes since v1" in post["content"]
    check("paper-history", world, "paper", "history", "demo")
    # a trial post to another channel is not recorded and does not bump the version
    check("circulate-trial-other-channel", world, "circulate", "demo", "--no-fetch", "-y", "--no-diff",
          "-c", "general", "--json", "version,channel,posted")
    assert posts_of(world)["posts"][-1]["to"] == "general"
    check("paper-history-after-trial", world, "paper", "history", "demo", "--json", "version")
    # the source zip holds exactly what the build read from git
    import zipfile
    z = next((world["tmp"] / "work").glob("demo-v2-*/out/demo-v2-source.zip"))
    assert sorted(n for n in zipfile.ZipFile(z).namelist() if not n.endswith("/")) == ["demo.tex", "sec.tex"]


def test_completion_matches_committed_file(world):
    r = subprocess.run([str(ZL), "completion", "zsh"], capture_output=True, text=True, check=True)
    committed = ROOT / "completions" / "_zl"
    if os.environ.get("ZL_UPDATE_GOLDEN") == "1":
        committed.parent.mkdir(exist_ok=True)
        committed.write_text(r.stdout)
    assert r.stdout == committed.read_text(), "completions/_zl is stale: run zl completion zsh > completions/_zl"
    if shutil.which("zsh"):
        z = subprocess.run(["zsh", "-n", str(committed)], capture_output=True, text=True)
        assert z.returncode == 0, z.stderr


def test_every_command_has_help():
    import importlib.machinery
    import importlib.util
    loader = importlib.machinery.SourceFileLoader("zl", str(ZL))
    spec = importlib.util.spec_from_loader("zl", loader)
    mod = importlib.util.module_from_spec(spec)
    import sys
    sys.modules["zl"] = mod  # dataclasses look the module up while the class is built
    loader.exec_module(mod)
    for c in mod.COMMANDS:
        r = subprocess.run([str(ZL), c.noun, c.verb, "--help"], capture_output=True, text=True)
        assert r.returncode == 0 and r.stdout.startswith("usage:"), (c.noun, c.verb)
    names = [(c.noun, c.verb) for c in mod.COMMANDS]
    assert len(names) == len(set(names))


def test_cite_hint_is_plain_words():
    """Coauthors comment as in a referee report; no notation to learn (Le, 2026-12-10)."""
    import importlib.machinery
    import importlib.util
    import sys
    loader = importlib.machinery.SourceFileLoader("zl", str(ZL))
    spec = importlib.util.spec_from_loader("zl", loader)
    mod = importlib.util.module_from_spec(spec)
    sys.modules["zl"] = mod
    loader.exec_module(mod)
    on, off = mod.cite_hint("v14", True), mod.cite_hint("v14", False)
    assert on.startswith("Point to a spot any way you like (page, equation, lemma)")
    assert '"v14, line 340"' in on
    assert off == "Point to a spot any way you like (page, equation, lemma)."
    for h in (on, off):
        assert "L:" not in h and "p. N" not in h and "l. M" not in h and "`" not in h


@needs_tex
def test_manuscript_in_subfolder(world):
    """main = notes/nested.tex compiles in notes/, as its author does; the zip keeps repo paths."""
    check("circulate-subfolder-dry-run", world, "circulate", "nested", "--no-fetch", "--dry-run",
          "--json", "version,posted")
    import zipfile
    z = next((world["tmp"] / "work").glob("nested-v1-*/out/nested-v1-source.zip"))
    names = [n for n in zipfile.ZipFile(z).namelist() if not n.endswith("/")]
    assert sorted(names) == ["notes/nested.tex", "notes/part.tex"]


@needs_tex
def test_rundir_repo_root(world):
    """rundir = "." compiles notes/rootrun.tex from the repo root, as \\input{notes/part} needs."""
    check("circulate-rundir-dry-run", world, "circulate", "rootrun", "--no-fetch", "--dry-run", "--json", "posted")
    import zipfile
    z = next((world["tmp"] / "work").glob("rootrun-v1-*/out/rootrun-v1-source.zip"))
    names = [n for n in zipfile.ZipFile(z).namelist() if not n.endswith("/")]
    assert sorted(names) == ["notes/part.tex", "notes/rootrun.tex"]


@needs_tex
def test_bibtex_error_is_a_note_not_a_failure(world):
    """A repeated .bib entry makes BibTeX fail; the build goes on (as latexmk -f) and says so."""
    out = check("circulate-bibtex-error", world, "circulate", "dupbib", "--no-fetch", "--dry-run",
                "--json", "posted")
    assert "BibTeX reported 1 error" in (GOLDEN / "circulate-bibtex-error.txt").read_text()
    assert "undefined reference" not in (GOLDEN / "circulate-bibtex-error.txt").read_text()


@needs_tex
def test_circulated_pdf_shows_labels_and_line_numbers(world):
    """Label names and line numbers are printed in the margin (the hint itself stays plain)."""
    w = next((world["tmp"] / "work").glob("demo-v2-*/out/demo-v2.pdf"))
    text = subprocess.run(["pdftotext", str(w), "-"], capture_output=True, text=True).stdout
    assert "L:a" in text and "S:main" in text


@needs_tex
def test_snapshot_posts_into_topic_and_records_nothing(world):
    hist = (world["tmp"] / "state" / "demo.json").read_text()
    check("snapshot-dry-run", world, "paper", "snapshot", "demo", "--no-fetch", "-t", "L:a: is u = 2?",
          "--dry-run", "--json", "sha,topic,posted")
    check("snapshot-post", world, "snapshot", "demo", "--no-fetch", "-t", "L:a: is u = 2?", "-y",
          "-n", "Look at the new equation.", "--json", "topic,posted")
    post = posts_of(world)["posts"][-1]
    assert post["topic"] == "L:a: is u = 2?" and post["to"] == "zl test"
    assert "not a circulated version" in post["content"]
    assert "[demo-snapshot-" in post["content"] and "source.zip" not in post["content"]
    assert (world["tmp"] / "state" / "demo.json").read_text() == hist  # no version recorded


def test_bare_json_on_send_is_a_usage_error_and_posts_nothing(world):
    """--json with no fields lists them on stderr and exits 2 before any API call."""
    before = len(posts_of(world)["posts"])
    check("message-send-bare-json", world, "message", "send", "zl test", "-t", "x", "-b", "hi", "--json")
    assert len(posts_of(world)["posts"]) == before


def test_dry_run_renders_and_posts_nothing(world):
    """--dry-run sends the text to messages/render; no post, no upload, even with --attach."""
    f = world["tmp"] / "notes.pdf"
    f.write_bytes(b"%PDF-1.4 dry\n")
    before = posts_of(world)
    check("message-send-dry-run", world, "send", "zl test", "-t", "draft v1", "-b", "Comment on $$x^2$$",
          "-a", str(f), "--dry-run")
    after = posts_of(world)
    assert (len(after["posts"]), len(after["uploads"])) == (len(before["posts"]), len(before["uploads"]))
    assert Fake.renders[-1] == "Comment on $$x^2$$"


def test_dry_run_flags_math_and_list_problems(world):
    """A 4-space sub-list under a numbered item and broken math: both reported, exit 6."""
    before = len(posts_of(world)["posts"])
    body = "1. First\n    - sub a\n2. Inline $$\\frac{1}{$$\n"
    check("message-send-dry-run-problems", world, "send", "zl test", "-t", "x", "-F", "-", "--dry-run",
          stdin=body)
    check("message-send-dry-run-problems-json", world, "send", "zl test", "-t", "x", "-F", "-", "--dry-run",
          "--json", "id,problems", stdin=body)
    assert len(posts_of(world)["posts"]) == before


def test_dry_run_correct_nesting_is_clean(world):
    check("message-send-dry-run-nested-ok", world, "send", "zl test", "-t", "x", "--dry-run",
          "-b", "1. First\n   - sub a\n2. Second")


def test_snapshot_needs_a_topic(world):
    check("snapshot-no-topic", world, "paper", "snapshot", "demo")


def test_channel_export_markdown(world):
    """Topics in order, resolved marked, reactions shown, links absolute; pages are followed."""
    out = check("channel-export", world, "channel", "export", "zl test")
    assert out.index("## status") < out.index("## draft v1") < out.index("## status  (resolved)")
    assert "DECISION: keep the uniform bound." in out and ":check: 1" in out
    assert "<SITE>/user_uploads/2/ab/notes.pdf" in (GOLDEN / "channel-export.txt").read_text()


def test_channel_export_with_files(world):
    out = world["tmp"] / "exp" / "discussion.md"
    out.parent.mkdir()
    check("channel-export-files", world, "channel", "export", "zl test", "-o", str(out),
          "--files", str(out.parent / "files"))
    text = out.read_text()
    assert "](files/notes.pdf)" in text
    assert (out.parent / "files" / "notes.pdf").read_bytes() == b"%PDF-1.4 fixture notes"


def test_channel_export_json(world):
    check("channel-export-json", world, "channel", "export", "zl test", "-t", "\u2714 status",
          "--json", "id,topic,reactions")


@pytest.fixture(scope="module")
def hooked(world):
    """A paper whose \\zlhook exists only when latexmk_args passes a -usepretex definition."""
    tmp = world["tmp"]
    repo = tmp / "hooked"
    repo.mkdir()
    genv = dict(os.environ, GIT_AUTHOR_NAME="T", GIT_AUTHOR_EMAIL="t@x", GIT_COMMITTER_NAME="T",
                GIT_COMMITTER_EMAIL="t@x", GIT_AUTHOR_DATE="2026-12-01T00:00:00Z",
                GIT_COMMITTER_DATE="2026-12-01T00:00:00Z")
    run = lambda *a: subprocess.run(["git", "-C", str(repo), *a], env=genv, check=True, capture_output=True)
    run("init", "-q", "-b", "master")
    (repo / "hook.tex").write_text("\\documentclass{article}\n\\begin{document}\nThe hook says \\zlhook.\n"
                                   "\\end{document}\n")
    run("add", ".")
    run("commit", "-q", "-m", "v1")
    papers = tmp / "papers-hooked.toml"
    papers.write_text(
        f'[paper.hooked]\nrepo = "{repo}"\nmain = "hook.tex"\nchannel = "zl test"\nref = "master"\n'
        "latexmk_args = ['-usepretex=\\def\\zlhook{hooked}']\n"
        f'[paper.unhooked]\nrepo = "{repo}"\nmain = "hook.tex"\nchannel = "zl test"\nref = "master"\n')
    bad = tmp / "papers-bad-args.toml"
    bad.write_text(f'[paper.bad]\nrepo = "{repo}"\nmain = "hook.tex"\nchannel = "zl test"\n'
                   "latexmk_args = '-usepretex'\n")
    return {"papers": str(papers), "bad": str(bad)}


@needs_tex
def test_latexmk_args_reach_latexmk(world, hooked):
    """latexmk_args go to latexmk: the -usepretex definition is what lets hook.tex compile."""
    env = {"ZL_PAPERS": hooked["papers"]}
    check("snapshot-latexmk-args-dry-run", world, "snapshot", "hooked", "--no-fetch", "-t", "hook",
          "--dry-run", "--json", "posted", env_extra=env)
    pdf = next((world["tmp"] / "work").glob("hooked-snapshot-*/out/hooked-snapshot-*.pdf"))
    text = subprocess.run(["pdftotext", str(pdf), "-"], capture_output=True, text=True).stdout
    assert "The hook says hooked." in " ".join(text.split())
    # the same paper without the key fails to build: the key, not the document, defines \zlhook
    check("snapshot-without-latexmk-args", world, "snapshot", "unhooked", "--no-fetch", "-t", "hook",
          "--dry-run", env_extra=env)


def test_latexmk_args_must_be_a_list(world, hooked):
    check("paper-list-bad-latexmk-args", world, "paper", "list", env_extra={"ZL_PAPERS": hooked["bad"]})


@pytest.fixture
def plain_papers(world):
    repo = world["tmp"] / "paper"
    good = world["tmp"] / "papers-plain.toml"
    good.write_text(f'[paper.plainpaper]\ntitle = "Plain paper"\nrepo = "{repo}"\nmain = "demo.tex"\n'
                    f'channel = "zl test"\nref = "master"\npost_style = "plain"\n')
    bad = world["tmp"] / "papers-bad-style.toml"
    bad.write_text(f'[paper.bad]\nrepo = "{repo}"\nmain = "demo.tex"\nchannel = "zl test"\n'
                   'post_style = "fancy"\n')
    return {"good": str(good), "bad": str(bad)}


@needs_tex
def test_plain_post_is_title_note_and_files_only(world, plain_papers):
    """--plain, or papers.toml post_style = "plain": no git line, no change count, no citing line
    and no build notes in the post; the record keeps sha, ref and date (Le, 2026-12-10)."""
    check("circulate-plain-dry-run", world, "circulate", "demo", "--no-fetch", "--dry-run", "--plain",
          "--version", "9", "-n", "Raluca's version, with our pass merged.", "--json", "posted")
    text = (GOLDEN / "circulate-plain-dry-run.txt").read_text()
    body = [line for line in text.splitlines() if line.startswith("  | ")]
    assert body == ["  | **Demo paper: draft v9**", "  | ", "  | Raluca's version, with our pass merged."]
    env = {"ZL_PAPERS": plain_papers["good"]}
    hist = world["tmp"] / "state" / "plainpaper.json"
    check("circulate-post-style-plain", world, "circulate", "plainpaper", "--no-fetch", "-y",
          "--version", "14", "--json", "version,posted", env_extra=env)
    post = posts_of(world)["posts"][-1]
    assert post["content"].startswith("**Plain paper: draft v14**")
    assert "git `" not in post["content"] and "Point to a spot" not in post["content"]
    assert "plainpaper-v14.pdf" in post["content"]
    rec = json.loads(hist.read_text())
    assert [r["version"] for r in rec] == [14] and len(rec[0]["sha"]) == 40 and rec[0]["ref"] == "master"


def test_post_style_must_be_full_or_plain(world, plain_papers):
    check("paper-list-bad-post-style", world, "paper", "list", env_extra={"ZL_PAPERS": plain_papers["bad"]})


@pytest.fixture
def label_papers(world):
    repo = world["tmp"] / "paper"
    good = world["tmp"] / "papers-labels.toml"
    good.write_text(f'[paper.nolabels]\ntitle = "No labels"\nrepo = "{repo}"\nmain = "demo.tex"\n'
                    f'channel = "zl test"\nref = "master"\nlabels = false\n')
    bad = world["tmp"] / "papers-bad-labels.toml"
    bad.write_text(f'[paper.bad]\nrepo = "{repo}"\nmain = "demo.tex"\nchannel = "zl test"\n'
                   'labels = "no"\n')
    return {"good": str(good), "bad": str(bad)}


def pdf_text(pattern: str, world) -> str:
    pdf = next((world["tmp"] / "work").glob(pattern))
    return subprocess.run(["pdftotext", str(pdf), "-"], capture_output=True, text=True).stdout


@needs_tex
def test_labels_false_leaves_label_names_out(world, label_papers):
    """papers.toml labels = false: drafts and snapshots of that paper have line numbers but no
    label names in the margin, without --no-labels (Le, 2026-12-10)."""
    env = {"ZL_PAPERS": label_papers["good"]}
    check("circulate-labels-false-dry-run", world, "circulate", "nolabels", "--no-fetch", "--dry-run",
          "--json", "posted", env_extra=env)
    assert "with margin labels" not in (GOLDEN / "circulate-labels-false-dry-run.txt").read_text()
    text = pdf_text("nolabels-v1-*/out/nolabels-v1.pdf", world)
    assert "L:a" not in text and "S:main" not in text
    assert any(line.strip().isdigit() for line in text.splitlines())  # line numbers stay
    check("snapshot-labels-false-dry-run", world, "snapshot", "nolabels", "--no-fetch", "-t", "t",
          "--dry-run", "--json", "posted", env_extra=env)
    assert "L:a" not in pdf_text("nolabels-snapshot-*/out/nolabels-snapshot-*.pdf", world)


@needs_tex
def test_no_labels_flag_still_works_for_one_post(world):
    """A paper with labels on (the default) loses them for one post with --no-labels."""
    check("circulate-no-labels-flag-dry-run", world, "circulate", "demo", "--no-fetch", "--dry-run",
          "--no-labels", "--no-diff", "--version", "7", "--json", "posted")
    assert "with margin labels" not in (GOLDEN / "circulate-no-labels-flag-dry-run.txt").read_text()
    assert "L:a" not in pdf_text("demo-v7-*/out/demo-v7.pdf", world)


def test_labels_must_be_true_or_false(world, label_papers):
    check("paper-list-bad-labels", world, "paper", "list", env_extra={"ZL_PAPERS": label_papers["bad"]})


@pytest.fixture(scope="module")
def moved(world):
    """A paper whose manuscript moves (drafts/paper.tex -> manuscript/paper.tex) after v1."""
    repo = world["tmp"] / "moved"
    repo.mkdir()
    genv = dict(os.environ, GIT_AUTHOR_NAME="T", GIT_AUTHOR_EMAIL="t@x", GIT_COMMITTER_NAME="T",
                GIT_COMMITTER_EMAIL="t@x", GIT_AUTHOR_DATE="2026-12-01T00:00:00Z",
                GIT_COMMITTER_DATE="2026-12-01T00:00:00Z")
    run = lambda *a: subprocess.run(["git", "-C", str(repo), *a], env=genv, check=True,
                                    capture_output=True, text=True).stdout.strip()
    run("init", "-q", "-b", "master")
    doc = "\\documentclass{article}\n\\begin{document}\n%s\n\\end{document}\n"
    (repo / "drafts").mkdir()
    (repo / "drafts" / "paper.tex").write_text(doc % "Old sentence.")
    run("add", ".")
    run("commit", "-q", "-m", "v1 in drafts/")
    v1 = run("rev-parse", "HEAD")
    (repo / "manuscript").mkdir()
    run("mv", "drafts/paper.tex", "manuscript/paper.tex")
    (repo / "manuscript" / "paper.tex").write_text(doc % "New sentence.")
    run("commit", "-q", "-am", "v2 in manuscript/")
    v2 = run("rev-parse", "HEAD")
    # branch bib: a file the papers.toml paths list that v2 does not have
    run("checkout", "-q", "-b", "bib")
    (repo / "manuscript" / "refs.bib").write_text("% none yet\n")
    run("add", ".")
    run("commit", "-q", "-m", "refs.bib")
    run("checkout", "-q", "master")
    def papers(main, extra="", ref="master", name=None):
        f = world["tmp"] / f"papers-moved-{name or main.split('/')[0]}.toml"
        f.write_text(f'[paper.moved]\nrepo = "{repo}"\nmain = "{main}"\npaths = ["{main}"{extra}]\n'
                     f'channel = "zl test"\nref = "{ref}"\n')
        return {"ZL_PAPERS": str(f)}
    return {"repo": repo, "v1": v1, "v2": v2, "old": papers("drafts/paper.tex"),
            "new": papers("manuscript/paper.tex"),
            "bib": papers("manuscript/paper.tex", ', "manuscript/refs.bib"', "bib", "bib")}


@needs_tex
def test_diff_base_built_from_the_recorded_path(world, moved):
    """v1 is circulated from drafts/; the paper then moves to manuscript/. The v2 diff takes v1
    from drafts/, where the v1 record says it was (before zl 0.9.0 the circulation aborted)."""
    hist = world["tmp"] / "state" / "moved.json"
    hist.unlink(missing_ok=True)
    r = subprocess.run([str(ZL), "circulate", "moved", "--no-fetch", "-y", "-r", moved["v1"]],
                       env=dict(world["env"], **moved["old"]), capture_output=True, text=True, timeout=300)
    assert r.returncode == 0, r.stderr
    rec = json.loads(hist.read_text())
    assert rec[-1]["main"] == "drafts/paper.tex" and rec[-1]["paths"] == ["drafts/paper.tex"]
    check("circulate-moved-diff-dry-run", world, "circulate", "moved", "--no-fetch", "--dry-run",
          "--json", "posted,files", env_extra=moved["new"])
    out = (GOLDEN / "circulate-moved-diff-dry-run.txt").read_text()
    assert "moved-v2-diff-v1.pdf" in out and "no diff PDF" not in out
    text = pdf_text("moved-v2-*/out/moved-v2-diff-v1.pdf", world)
    assert "Old" in text and "New" in text  # latexdiff marked the change across the move
    # paper history shows where each version was
    h = subprocess.run([str(ZL), "paper", "history", "moved", "--json", "version,main,paths"],
                       env=dict(world["env"], **moved["new"]), capture_output=True, text=True, timeout=60)
    assert json.loads(h.stdout) == [{"version": 1, "main": "drafts/paper.tex", "paths": ["drafts/paper.tex"]}]


@needs_tex
def test_failed_diff_is_a_note_not_an_abort(world, moved):
    """A record from before zl 0.9.0 has no main: zl assumes the paper has not moved. When the
    path is not in the base commit, the diff fails, and that is a note: the draft still goes out."""
    hist = world["tmp"] / "state" / "moved.json"
    hist.write_text(json.dumps([{"version": 1, "sha": moved["v1"], "ref": "master", "since": None,
                                 "time": "2026-12-01T00:00:00+00:00", "channel": "zl test",
                                 "topic": "draft v1", "messageId": 1, "url": "", "files": []}]) + "\n")
    check("circulate-diff-fails-dry-run", world, "circulate", "moved", "--no-fetch", "--dry-run",
          "--json", "posted", env_extra=moved["new"])
    out = (GOLDEN / "circulate-diff-fails-dry-run.txt").read_text()
    assert "exit: 0" in out and "moved-v2.pdf" in out
    assert "_no diff PDF: manuscript/paper.tex is not in v1; --since a commit that has it" in out
    # --since a commit that has the current path diffs normally
    since = subprocess.run(["git", "-C", str(moved["repo"]), "rev-parse", "HEAD"], capture_output=True,
                           text=True).stdout.strip()
    r = subprocess.run([str(ZL), "circulate", "moved", "--no-fetch", "--dry-run", "--since", since],
                       env=dict(world["env"], **moved["new"]), capture_output=True, text=True, timeout=300)
    assert r.returncode == 0 and "diff skipped" in r.stderr
    # the manuscript is in the base but another listed file is not: git fails, still only a note
    hist.write_text(json.dumps([{"version": 1, "sha": moved["v2"], "ref": "master", "since": None,
                                 "time": "2026-12-01T00:00:00+00:00", "channel": "zl test",
                                 "topic": "draft v1", "messageId": 1, "url": "", "files": [],
                                 "main": "manuscript/paper.tex",
                                 "paths": ["manuscript/paper.tex", "manuscript/refs.bib"]}]) + "\n")
    r = subprocess.run([str(ZL), "circulate", "moved", "--no-fetch", "--dry-run"],
                       env=dict(world["env"], **moved["bib"]), capture_output=True, text=True, timeout=300)
    assert r.returncode == 0, r.stderr
    assert "_no diff PDF: " in r.stderr and "refs.bib" in r.stderr and "moved-v2.pdf" in r.stderr


def test_invite_list_never_prints_a_link(world):
    """An invitation link is a credential: no output mode may show it, even --json with every
    field. The field list comes from zl itself (bare --json), so a new field is covered too."""
    r = subprocess.run([str(ZL), "invite", "list", "--json"], env=world["env"],
                       capture_output=True, text=True, timeout=60)
    assert r.returncode == 2
    fields = [line.strip() for line in r.stderr.splitlines()[1:] if line.strip()]
    assert "email" in fields and "expires" in fields
    runs = [[], ["--json", ",".join(fields)], ["--json", ",".join(fields), "--jq", "."],
            ["--json", "link_url,key,url"], ["--json"]]
    for extra in runs:
        for tty in ("0", "1"):
            env = dict(world["env"], ZL_FORCE_TTY=tty)
            r = subprocess.run([str(ZL), "invite", "list", *extra], env=env,
                               capture_output=True, text=True, timeout=60)
            out = r.stdout + r.stderr
            assert INVITE_SECRET not in out and "/join/" not in out, (extra, tty)
    every = json.loads(subprocess.run([str(ZL), "invite", "list", "--json", ",".join(fields)],
                                      env=world["env"], capture_output=True, text=True).stdout)
    assert [i["email"] for i in every] == ["ana@example.org", None]
    assert all(set(i) == set(fields) for i in every)


@pytest.fixture
def invites():
    """Invitations made by a test are forgotten after it, so `invite list` goldens stay put."""
    Fake.invites.clear()
    yield Fake.invites
    Fake.invites.clear()


def zl_run(world, *argv, **env):
    return subprocess.run([str(ZL), *argv], env=dict(world["env"], **env), capture_output=True,
                          text=True, timeout=60, stdin=subprocess.DEVNULL)


def test_invite_create_makes_guests_in_named_channels_only(world, invites):
    r = zl_run(world, "invite", "create", "bo@example.org", "cy@example.org", "-c", "zl test", "-y",
               "--json", "id,email,role")
    assert r.returncode == 0, r.stderr
    assert json.loads(r.stdout) == [{"id": 50, "email": "bo@example.org", "role": "guest"},
                                    {"id": 51, "email": "cy@example.org", "role": "guest"}]
    form = invites[0]["form"]
    assert form["invitee_emails"] == "bo@example.org,cy@example.org"
    assert json.loads(form["invite_as"]) == 600
    assert json.loads(form["include_realm_default_subscriptions"]) is False
    assert json.loads(form["stream_ids"]) == [20]
    assert "invite_expires_in_minutes" not in form
    assert INVITE_SECRET not in r.stdout + r.stderr and "/join/" not in r.stdout + r.stderr


def test_invite_create_member_and_defaults_only_when_asked(world, invites):
    r = zl_run(world, "invite", "create", "bo@example.org", "-c", "zl test", "-c", "general",
               "--member", "--default-channels", "--expires-days", "7", "-y", "--json", "role")
    assert r.returncode == 0, r.stderr
    assert json.loads(r.stdout) == [{"role": "member"}]
    form = invites[0]["form"]
    assert json.loads(form["invite_as"]) == 400
    assert json.loads(form["include_realm_default_subscriptions"]) is True
    assert json.loads(form["stream_ids"]) == [20, 2]
    assert json.loads(form["invite_expires_in_minutes"]) == 7 * 24 * 60


def test_invite_create_dry_run_and_no_terminal_send_nothing(world, invites):
    r = zl_run(world, "invite", "create", "bo@example.org", "-c", "zl test", "--dry-run")
    assert r.returncode == 0, r.stderr
    assert "as:       guest" in r.stderr and "default channels: no" in r.stderr
    assert "no invitation made" in r.stderr
    r = zl_run(world, "invite", "create", "bo@example.org", "-c", "zl test")
    assert r.returncode == 2 and "refusing to invite without --yes" in r.stderr
    assert invites == []


def test_invite_create_refusals(world, invites):
    cases = [(["ana@example.org", "-c", "zl test", "-y"], "already invited"),
             (["not-an-address", "-c", "zl test", "-y"], "not an email address"),
             (["bo@example.org", "-c", "nope", "-y"], "no channel 'nope'"),
             (["bo@example.org", "-c", "zl test", "--expires-days", "0", "-y"], "at least 1"),
             (["bo@example.org", "-y"], "--channel")]
    for argv, msg in cases:
        r = zl_run(world, "invite", "create", *argv)
        assert r.returncode != 0 and msg in r.stderr, (argv, r.stderr)
    assert invites == []
