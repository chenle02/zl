#!/usr/bin/env python3
"""zl: a command-line client for Zulip, in the style of gh, for research groups that
discuss LaTeX papers kept in git.

Nouns and verbs (`zl channel list`, `zl paper circulate my-paper`), --json/--jq on every
list and view, tab-separated output when piped, documented exit codes. One command table
(COMMANDS) drives dispatch, help and the zsh completion. Standard library only.
"""
from __future__ import annotations

import argparse
import configparser
import datetime as dt
import hashlib
import html
import json
import mimetypes
import os
import re
import shutil
import subprocess
import sys
import tarfile
import io
import tomllib
import urllib.error
import urllib.parse
import urllib.request
import uuid
import zipfile
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Callable

VERSION = "0.10.0"
XDG_CONFIG = Path(os.environ.get("XDG_CONFIG_HOME") or Path.home() / ".config")
XDG_DATA = Path(os.environ.get("XDG_DATA_HOME") or Path.home() / ".local/share")

# Exit codes (zl help exit-codes)
EXIT_OK, EXIT_ERROR, EXIT_USAGE, EXIT_AUTH, EXIT_BUILD, EXIT_RENDER = 0, 1, 2, 4, 5, 6
EXIT_CODES = [
    (EXIT_OK, "success"),
    (EXIT_ERROR, "error (network, server, git)"),
    (EXIT_USAGE, "usage error, or cancelled at a confirmation"),
    (EXIT_AUTH, "not authenticated: missing config or the server refused the key"),
    (EXIT_BUILD, "paper circulate: the LaTeX build failed"),
    (EXIT_RENDER, "message send --dry-run: the preview shows rendering problems"),
]


class ZlError(Exception):
    def __init__(self, message: str, code: int = EXIT_ERROR):
        super().__init__(message)
        self.code = code


# ---------------------------------------------------------------- configuration

def config_path() -> Path:
    return Path(os.environ.get("ZL_CONFIG", XDG_CONFIG / "zl/zuliprc"))


def papers_path() -> Path:
    return Path(os.environ.get("ZL_PAPERS", XDG_CONFIG / "zl/papers.toml"))


def state_dir() -> Path:
    return Path(os.environ.get("ZL_STATE", XDG_DATA / "zl/circulations"))


def work_dir() -> Path:
    return Path(os.environ.get("ZL_WORK", Path.home() / ".cache/zl/circulate"))


def now() -> dt.datetime:
    fixed = os.environ.get("ZL_NOW")  # tests freeze the wall clock here
    if fixed:
        return dt.datetime.fromisoformat(fixed)
    return dt.datetime.now().astimezone()


def iso(ts: float | int) -> str:
    tz = now().tzinfo if os.environ.get("ZL_NOW") else None
    return dt.datetime.fromtimestamp(ts, tz=tz).astimezone(tz).isoformat(timespec="seconds")


def load_papers() -> dict[str, dict]:
    p = papers_path()
    if not p.exists():
        raise ZlError(f"no paper table at {p}")
    data = tomllib.loads(p.read_text())
    papers = data.get("paper", {})
    for alias, entry in papers.items():
        for key in ("repo", "main", "channel"):
            if key not in entry:
                raise ZlError(f"{p}: paper {alias!r} lacks {key!r}")
        args = entry.get("latexmk_args", [])
        if not (isinstance(args, list) and all(isinstance(a, str) for a in args)):
            raise ZlError(f"{p}: paper {alias!r}: latexmk_args must be a list of strings")
        if entry.get("post_style", "full") not in ("full", "plain"):
            raise ZlError(f"{p}: paper {alias!r}: post_style must be \"full\" or \"plain\"")
        if not isinstance(entry.get("labels", True), bool):
            raise ZlError(f"{p}: paper {alias!r}: labels must be true or false")
        entry.setdefault("labels", True)
        entry.setdefault("title", alias)
        entry.setdefault("ref", "origin/master")
        entry["repo"] = str(Path(entry["repo"]).expanduser())
    return papers


# ---------------------------------------------------------------- HTTP client

class Client:
    def __init__(self) -> None:
        path = config_path()
        if not path.exists():
            raise ZlError(f"not logged in: no config at {path} (see zl help auth)", EXIT_AUTH)
        cp = configparser.ConfigParser()
        cp.read(path)
        try:
            self.email = cp["api"]["email"]
            self.key = cp["api"]["key"]
            self.site = cp["api"]["site"].rstrip("/")
        except KeyError as e:
            raise ZlError(f"{path}: missing {e} in [api]", EXIT_AUTH) from None
        import base64
        token = base64.b64encode(f"{self.email}:{self.key}".encode()).decode()
        self.auth = f"Basic {token}"

    def _call(self, method: str, path: str, params: dict | None = None,
              body: bytes | None = None, ctype: str | None = None) -> dict:
        url = f"{self.site}/api/v1/{path}"
        if params and method == "GET":
            url += "?" + urllib.parse.urlencode(params)
        elif params:
            body = urllib.parse.urlencode(params).encode()
            ctype = "application/x-www-form-urlencoded"
        req = urllib.request.Request(url, data=body, method=method)
        req.add_header("Authorization", self.auth)
        req.add_header("User-Agent", f"zl/{VERSION}")
        if ctype:
            req.add_header("Content-Type", ctype)
        try:
            with urllib.request.urlopen(req, timeout=120) as r:
                data = json.loads(r.read().decode())
        except urllib.error.HTTPError as e:
            try:
                data = json.loads(e.read().decode())
            except Exception:
                data = {"msg": e.reason}
            code = EXIT_AUTH if e.code == 401 else EXIT_ERROR
            raise ZlError(f"server: {data.get('msg', e.reason)} (HTTP {e.code})", code) from None
        except urllib.error.URLError as e:
            raise ZlError(f"cannot reach {self.site}: {e.reason}") from None
        if data.get("result") != "success":
            raise ZlError(f"server: {data.get('msg', 'unknown error')}")
        return data

    def get(self, path: str, **params: Any) -> dict:
        return self._call("GET", path, {k: v for k, v in params.items() if v is not None})

    def post(self, path: str, **params: Any) -> dict:
        return self._call("POST", path, params)

    def download(self, upload_path: str) -> bytes:
        """The bytes of an uploaded file, given its /user_uploads/... path (asks the API for a
        short-lived URL first, as Zulip requires for API clients)."""
        rel = upload_path.split("/user_uploads/", 1)[1]
        temp = self.get(f"user_uploads/{rel}")["url"]
        req = urllib.request.Request(self.site + temp if temp.startswith("/") else temp)
        req.add_header("User-Agent", f"zl/{VERSION}")
        try:
            with urllib.request.urlopen(req, timeout=120) as r:
                return r.read()
        except urllib.error.URLError as e:
            raise ZlError(f"cannot download {upload_path}: {getattr(e, 'reason', e)}") from None

    def upload(self, file: Path) -> dict:
        boundary = uuid.uuid4().hex
        ctype = mimetypes.guess_type(file.name)[0] or "application/octet-stream"
        body = (f"--{boundary}\r\nContent-Disposition: form-data; name=\"file\"; "
                f"filename=\"{file.name}\"\r\nContent-Type: {ctype}\r\n\r\n").encode()
        body += file.read_bytes() + f"\r\n--{boundary}--\r\n".encode()
        data = self._call("POST", "user_uploads", body=body,
                          ctype=f"multipart/form-data; boundary={boundary}")
        url = data.get("url") or data.get("uri")
        return {"name": file.name, "url": url, "size": file.stat().st_size,
                "sha256": hashlib.sha256(file.read_bytes()).hexdigest()}


# ---------------------------------------------------------------- output

def select(row: dict, fields: list[str]) -> dict:
    return {f: row.get(f) for f in fields}


def emit(rows: list[dict] | dict, args: argparse.Namespace, columns: list[str]) -> None:
    """One printer for --json, piped (TSV) and terminal output."""
    if args.json is not None:
        fields = args.json
        out = [select(r, fields) for r in rows] if isinstance(rows, list) else select(rows, fields)
        text = json.dumps(out, ensure_ascii=False, indent=None if args.jq else 2)
        if args.jq:
            if not shutil.which("jq"):
                raise ZlError("--jq needs the jq program on PATH")
            r = subprocess.run(["jq", "-r", args.jq], input=text, text=True, capture_output=True)
            if r.returncode:
                raise ZlError(f"jq: {r.stderr.strip()}", EXIT_USAGE)
            sys.stdout.write(r.stdout)
        else:
            print(text)
        return

    def cell(v: Any) -> str:
        if isinstance(v, bool):
            return "yes" if v else "no"
        if v is None:
            return ""
        return str(v).replace("\t", " ").replace("\n", " ")

    tty = sys.stdout.isatty() or os.environ.get("ZL_FORCE_TTY") == "1"
    if isinstance(rows, dict):
        width = max(len(c) for c in columns)
        for c in columns:
            print(f"{c + ':':<{width + 1}} {cell(rows.get(c))}" if tty else f"{c}:\t{cell(rows.get(c))}")
        return
    table = [[cell(r.get(c)) for c in columns] for r in rows]
    if not tty:
        for line in table:
            print("\t".join(line))
        return
    if not table:
        return
    widths = [max(len(line[i]) for line in table) for i in range(len(columns))]
    for line in table:
        print("  ".join(v.ljust(widths[i]) for i, v in enumerate(line)).rstrip())


# ---------------------------------------------------------------- data commands

ROLE_NAMES = {100: "owner", 200: "admin", 300: "moderator", 400: "member", 600: "guest"}


def find_channel(c: Client, name: str) -> dict:
    subs = c.get("users/me/subscriptions")["subscriptions"]
    for s in subs:
        if s["name"] == name or str(s["stream_id"]) == name:
            return s
    lower = [s for s in subs if s["name"].lower() == name.lower()]
    if len(lower) == 1:
        return lower[0]
    raise ZlError(f"no channel {name!r} among your subscriptions (zl channel list)")


def channel_rows(c: Client) -> list[dict]:
    subs = c.get("users/me/subscriptions")["subscriptions"]
    try:
        folders = {f["id"]: f["name"] for f in c.get("channel_folders")["channel_folders"]}
    except ZlError:
        folders = {}
    rows = [{
        "id": s["stream_id"], "name": s["name"], "description": s.get("description", ""),
        "private": bool(s.get("invite_only")), "folder": folders.get(s.get("folder_id"), ""),
    } for s in subs]
    return sorted(rows, key=lambda r: (r["folder"], r["name"].lower()))


def cmd_auth_status(args):
    c = Client()
    me = c.get("users/me")
    row = {"site": c.site, "email": me.get("email"), "name": me.get("full_name"),
           "userId": me.get("user_id"), "role": ROLE_NAMES.get(me.get("role"), me.get("role")),
           "bot": bool(me.get("is_bot")), "config": str(config_path())}
    emit(row, args, ["site", "name", "email", "role", "bot", "config"])


def cmd_channel_list(args):
    emit(channel_rows(Client()), args, ["name", "folder", "private"])


# stream_post_policy, the setting before can_send_message_group (Zulip < 10)
POST_POLICY = {1: "everyone", 2: "administrators", 3: "full members", 4: "moderators"}


def who_can_post(c: Client, s: dict) -> str | None:
    """can_send_message_group in words: a system group ("role:everyone" -> "everyone"), a named
    group, or the users and groups of an unnamed group; else the older stream_post_policy."""
    g = s.get("can_send_message_group")
    if g is None:
        return POST_POLICY.get(s.get("stream_post_policy"))
    groups = {x["id"]: x["name"].removeprefix("role:") for x in c.get("user_groups")["user_groups"]}
    if isinstance(g, int):
        return groups.get(g, f"group {g}")
    users = {u["user_id"]: u["full_name"] for u in c.get("users")["members"]} if g["direct_members"] else {}
    names = [users.get(u, f"user {u}") for u in g["direct_members"]]
    names += [groups.get(x, f"group {x}") for x in g["direct_subgroups"]]
    return ", ".join(names) or "nobody"


def cmd_channel_view(args):
    c = Client()
    s = find_channel(c, args.channel)
    rows = {r["id"]: r for r in channel_rows(c)}
    row = dict(rows[s["stream_id"]])
    try:
        row["subscribers"] = len(c.get(f"streams/{s['stream_id']}/members")["subscribers"])
    except ZlError:
        row["subscribers"] = None
    row["historyPublic"] = s.get("history_public_to_subscribers")
    row["canPost"] = who_can_post(c, s)
    emit(row, args, ["name", "id", "folder", "private", "subscribers", "historyPublic", "canPost",
                     "description"])


def cmd_topic_list(args):
    c = Client()
    s = find_channel(c, args.channel)
    topics = c.get(f"users/me/{s['stream_id']}/topics")["topics"]
    rows = [{"name": t["name"], "lastMessageId": t["max_id"]} for t in topics]
    emit(rows[: args.limit], args, ["name", "lastMessageId"])


def message_row(m: dict) -> dict:
    return {"id": m["id"], "sender": m.get("sender_full_name"), "senderEmail": m.get("sender_email"),
            "channel": m.get("display_recipient") if isinstance(m.get("display_recipient"), str) else None,
            "topic": m.get("subject"), "time": iso(m["timestamp"]), "content": m.get("content", "")}


def all_messages(c: Client, narrow: list[dict]) -> list[dict]:
    """Every message matching narrow, oldest first (pages of 1000)."""
    out: list[dict] = []
    anchor: Any = "oldest"
    while True:
        data = c.get("messages", anchor=anchor, num_before=0, num_after=1000,
                     include_anchor="true" if anchor == "oldest" else "false",
                     narrow=json.dumps(narrow), apply_markdown="false")
        msgs = data["messages"]
        out += msgs
        if data.get("found_newest", True) or not msgs:
            return out
        anchor = msgs[-1]["id"]


UPLOAD_LINK = re.compile(r"\]\((/user_uploads/[^)\s]+)\)")


def reactions_text(m: dict) -> str:
    counts: dict[str, int] = {}
    for r in m.get("reactions", []):
        counts[r["emoji_name"]] = counts.get(r["emoji_name"], 0) + 1
    return ", ".join(f":{k}: {v}" for k, v in counts.items())


def cmd_channel_export(args):
    """The channel's discussion as Markdown, topic by topic; optionally with its files."""
    c = Client()
    channel = find_channel(c, args.channel)["name"]
    narrow = [{"operator": "channel", "operand": channel}]
    if args.topic:
        narrow.append({"operator": "topic", "operand": args.topic})
    msgs = all_messages(c, narrow)
    if args.json is not None:
        return emit([dict(message_row(m), reactions=reactions_text(m)) for m in msgs], args,
                    ["id", "time", "sender", "topic", "content"])
    out_path = Path(args.output) if args.output else None
    files_dir = Path(args.files) if args.files else None
    saved: dict[str, str] = {}
    used_names: set[str] = set()

    def link(match: re.Match) -> str:
        path = match.group(1)
        if not files_dir:
            return f"]({c.site}{path})"
        if path not in saved:
            name = path.rstrip("/").split("/")[-1]
            if name in used_names:  # two different uploads with one file name
                name = f"{path.split('/')[-2]}-{name}"
            used_names.add(name)
            target = files_dir / name
            files_dir.mkdir(parents=True, exist_ok=True)
            target.write_bytes(c.download(path))
            base = out_path.parent if out_path else Path.cwd()
            saved[path] = os.path.relpath(target, base)
        return f"]({saved[path]})"

    topics: dict[str, list[dict]] = {}
    for m in msgs:
        topics.setdefault(m["subject"], []).append(m)
    lines = [f"# {channel}: Zulip discussion", "",
             f"Exported {now().isoformat(timespec='seconds')} from {c.site} by zl {VERSION}: "
             f"{len(msgs)} messages in {len(topics)} topics, oldest first. Times are "
             f"{'UTC' if os.environ.get('TZ') == 'UTC' else 'local'}."]
    lines += ["Files are saved beside this export." if files_dir else
              "File links point to the server and need a login.", ""]
    for topic, tm in topics.items():
        resolved = topic.startswith("\u2714 ")
        title = topic[2:] if resolved else topic
        lines += [f"## {title}" + ("  (resolved)" if resolved else ""), ""]
        for m in tm:
            when = dt.datetime.fromisoformat(iso(m["timestamp"])).strftime("%Y-%m-%d %H:%M")
            head = f"**{m.get('sender_full_name')}** · {when} · #{m['id']}"
            r = reactions_text(m)
            lines += [head + (f" · {r}" if r else ""), "",
                      UPLOAD_LINK.sub(link, m.get("content", "")).rstrip(), ""]
    text = "\n".join(lines).rstrip() + "\n"
    if out_path:
        out_path.write_text(text)
        log(f"wrote {out_path}: {len(msgs)} messages, {len(topics)} topics"
            + (f", {len(saved)} file(s) in {files_dir}" if files_dir else ""))
    else:
        sys.stdout.write(text)


def cmd_message_list(args):
    c = Client()
    narrow = [{"operator": "channel", "operand": find_channel(c, args.channel)["name"]}]
    if args.topic:
        narrow.append({"operator": "topic", "operand": args.topic})
    data = c.get("messages", anchor="newest", num_before=args.limit, num_after=0,
                 narrow=json.dumps(narrow), apply_markdown="false")
    emit([message_row(m) for m in data["messages"]], args, ["id", "time", "sender", "topic", "content"])


def attachment_line(up: dict) -> str:
    return f"[{up['name']}]({up['url']})"


# What Zulip 13 renders when a message goes wrong (checked against the server, 2026-12-09):
# math it cannot parse becomes <span class="tex-error">SOURCE</span>, and a list item it cannot
# nest (a "- " sub-list indented 4 spaces under "1.") becomes a paragraph starting "- ".
TEX_ERROR = re.compile(r'<span class="(?:tex-error|katex-error)"[^>]*>(.*?)</span>', re.S)
LITERAL_MARKER = re.compile(r"(?:<p>|<br>\s*)((?:[-*+]|\d+[.)]) [^<]*)")


def render_problems(rendered: str) -> list[dict]:
    """Problems in a message's rendered HTML: math that did not render, list markers shown as text."""
    text = lambda s: " ".join(html.unescape(re.sub(r"<[^>]+>", "", s)).split())[:60]
    found = [(m.start(), "math", m) for m in TEX_ERROR.finditer(rendered)]
    found += [(m.start(), "list", m) for m in LITERAL_MARKER.finditer(rendered)]
    return [{"kind": k, "text": text(m.group(1))} for _, k, m in sorted(found, key=lambda t: t[0])]


PROBLEM_HINTS = {"math": "math does not render", "list": "list marker shown as text (indent a "
                 "sub-list 2 or 3 spaces under its item, not 4)"}


def preview_message(c: Client, channel: str, args, body: str, files: list[Path]) -> None:
    """--dry-run: render through the server, report problems; post and upload nothing."""
    rendered = c.post("messages/render", content=body.rstrip())["rendered"]
    probs = render_problems(rendered)
    row = {"id": None, "channel": channel, "topic": args.topic, "url": None,
           "attachments": [{"name": f.name, "url": None, "size": f.stat().st_size} for f in files],
           "rendered": rendered, "problems": probs}
    if args.json is not None:
        emit(row, args, [])
    else:
        print(f"Preview of a message to {channel} > {args.topic}: nothing posted"
              + (f", {len(files)} attachment(s) not uploaded" if files else "") + ".")
        for p in probs:
            print(f"  {PROBLEM_HINTS[p['kind']]}: {p['text']}")
        print(f"{len(probs)} problem(s) found." if probs else "No rendering problems found.")
    if probs:
        raise ZlError(f"preview: {len(probs)} rendering problem(s); nothing posted", EXIT_RENDER)


def cmd_message_send(args):
    c = Client()
    channel = find_channel(c, args.channel)["name"]
    if args.body_file:
        body = Path(args.body_file).read_text() if args.body_file != "-" else sys.stdin.read()
    elif args.body is not None:
        body = args.body
    else:
        raise ZlError("give --body or --body-file", EXIT_USAGE)
    files = [Path(f) for f in args.attach or []]
    for f in files:
        if not f.is_file():
            raise ZlError(f"no such file: {f}", EXIT_USAGE)
    if args.dry_run:
        return preview_message(c, channel, args, body, files)
    ups = [c.upload(f) for f in files]
    content = body.rstrip() + ("\n\n" + "\n".join(attachment_line(u) for u in ups) if ups else "")
    data = c.post("messages", type="stream", to=channel, topic=args.topic, content=content)
    row = {"id": data["id"], "channel": channel, "topic": args.topic,
           "url": message_url(c.site, channel_id(c, channel), channel, args.topic, data["id"]),
           "attachments": ups}
    emit(row, args, ["id", "channel", "topic", "url"])


def channel_id(c: Client, name: str) -> int:
    return find_channel(c, name)["stream_id"]


def message_url(site: str, cid: int, channel: str, topic: str, mid: int) -> str:
    # Zulip's encodeHashComponent: percent-encode, also ( ) and ., then % becomes .
    enc = lambda s: urllib.parse.quote(s.replace(" ", "-"), safe="").replace(".", "%2E").replace("%", ".")
    return f"{site}/#narrow/channel/{cid}-{enc(channel)}/topic/{enc(topic)}/near/{mid}"


def cmd_user_list(args):
    c = Client()
    rows = [{"id": u["user_id"], "name": u["full_name"], "email": u.get("delivery_email") or u["email"],
             "role": ROLE_NAMES.get(u.get("role"), u.get("role")), "bot": bool(u.get("is_bot")),
             "active": bool(u.get("is_active", True))}
            for u in c.get("users")["members"]]
    emit(sorted(rows, key=lambda r: r["id"]), args, ["id", "name", "email", "role"])


def cmd_invite_list(args):
    """Pending invitations. An invitation link is a credential: each row is built from the
    fields below only, so a link the server returns (reusable invitations carry `link_url`)
    can reach no output mode."""
    c = Client()
    invites = c.get("invites")["invites"]
    users = {u["user_id"]: u["full_name"] for u in c.get("users")["members"]} if invites else {}
    rows = [{"id": i["id"],
             "email": i.get("email"),
             "role": ROLE_NAMES.get(i.get("invited_as"), i.get("invited_as")),
             "invitedAt": iso(i["invited"]) if i.get("invited") else None,
             "expires": iso(i["expiry_date"]) if i.get("expiry_date") else "never",
             "invitedBy": users.get(i.get("invited_by_user_id"), i.get("invited_by_user_id")),
             "reusable": bool(i.get("is_multiuse"))}
            for i in invites]
    emit(sorted(rows, key=lambda r: r["id"]), args, ["id", "email", "role", "expires", "invitedBy", "reusable"])


def cmd_invite_create(args):
    """Invite people by email: as guests, in the named channels only, unless --member or
    --default-channels say otherwise. Zulip itself makes a member when no role is given, and a
    member can open every public channel the moment they join."""
    emails = list(dict.fromkeys(e.strip() for e in args.emails))
    bad = [e for e in emails if "@" not in e or "," in e or " " in e]
    if bad:
        raise ZlError(f"not an email address: {', '.join(bad)}", EXIT_USAGE)
    if args.expires_days is not None and args.expires_days < 1:
        raise ZlError("--expires-days must be at least 1", EXIT_USAGE)
    c = Client()
    channels = [find_channel(c, ch) for ch in dict.fromkeys(args.channel)]
    pending = {i.get("email") for i in c.get("invites")["invites"]}
    again = [e for e in emails if e in pending]
    if again:
        raise ZlError(f"already invited (zl invite list): {', '.join(again)}", EXIT_USAGE)
    role = 400 if args.member else 600
    log(f"invite:   {', '.join(emails)}")
    log(f"as:       {ROLE_NAMES[role]}")
    log(f"channels: {', '.join(s['name'] for s in channels)}")
    log(f"default channels: {'yes' if args.default_channels else 'no'}")
    log(f"expires:  {f'in {args.expires_days} days' if args.expires_days else 'server default'}")
    log("Zulip emails each address an invitation link.")
    if args.dry_run:
        log("dry run: no invitation made, no email sent")
        return
    n = len(emails)
    ask(f"Send {'this invitation' if n == 1 else f'these {n} invitations'}?", args, "invite")
    params = {"invitee_emails": ",".join(emails),
              "stream_ids": json.dumps([s["stream_id"] for s in channels]),
              "invite_as": json.dumps(role),
              "include_realm_default_subscriptions": json.dumps(bool(args.default_channels))}
    if args.expires_days:
        params["invite_expires_in_minutes"] = json.dumps(args.expires_days * 24 * 60)
    c.post("invites", **params)
    # The server answers with no ids: read them back, the newest invitation per address, built
    # from the printable fields only (the link is a credential, as in cmd_invite_list).
    newest = {}
    for i in sorted(c.get("invites")["invites"], key=lambda i: i["id"]):
        if i.get("email") in emails:
            newest[i["email"]] = {"id": i["id"], "email": i["email"],
                                  "role": ROLE_NAMES.get(i.get("invited_as"), i.get("invited_as")),
                                  "expires": iso(i["expiry_date"]) if i.get("expiry_date") else "never"}
    emit([newest[e] for e in emails if e in newest], args, ["id", "email", "role", "expires"])


def cmd_file_upload(args):
    c = Client()
    rows = []
    for f in args.files:
        p = Path(f)
        if not p.is_file():
            raise ZlError(f"no such file: {p}", EXIT_USAGE)
        up = c.upload(p)
        up["url"] = c.site + up["url"] if up["url"].startswith("/") else up["url"]
        rows.append(up)
    emit(rows, args, ["name", "url"])


# ---------------------------------------------------------------- papers

def history_file(alias: str) -> Path:
    return state_dir() / f"{alias}.json"


def load_history(alias: str) -> list[dict]:
    p = history_file(alias)
    return json.loads(p.read_text()) if p.exists() else []


def cmd_paper_list(args):
    rows = []
    for alias, e in load_papers().items():
        hist = load_history(alias)
        rows.append({"alias": alias, "title": e["title"], "channel": e["channel"], "repo": e["repo"],
                     "main": e["main"], "ref": e["ref"],
                     "lastVersion": hist[-1]["version"] if hist else None,
                     "lastCirculated": hist[-1]["time"] if hist else None})
    emit(rows, args, ["alias", "channel", "lastVersion", "lastCirculated"])


def cmd_paper_history(args):
    paper(args.alias)
    rows = [{k: h.get(k) for k in ("version", "sha", "ref", "time", "channel", "topic", "messageId", "url",
                                   "main", "paths")}
            for h in load_history(args.alias)]
    emit(rows, args, ["version", "time", "sha", "topic"])


def paper(alias: str) -> dict:
    papers = load_papers()
    if alias not in papers:
        raise ZlError(f"unknown paper {alias!r}; known: {', '.join(papers) or 'none'}", EXIT_USAGE)
    return papers[alias]


def git(repo: str, *argv: str, binary: bool = False) -> Any:
    r = subprocess.run(["git", "-C", repo, *argv], capture_output=True, text=not binary)
    if r.returncode:
        err = r.stderr if not binary else r.stderr.decode(errors="replace")
        raise ZlError(f"git {' '.join(argv)}: {err.strip()}")
    return r.stdout


def extract(repo: str, sha: str, dest: Path, paths: list[str] | None = None) -> None:
    """Write the tree at sha into dest (only `paths` if given), skipping symlinks that leave it."""
    dest.mkdir(parents=True)
    tar = git(repo, "archive", "--format=tar", sha, "--", *(paths or []), binary=True)

    outside: list[str] = []

    def keep(member, path):
        try:
            return tarfile.data_filter(member, path)
        except tarfile.FilterError:
            if member.issym():
                outside.append(member.name)
            return None

    with tarfile.open(fileobj=io.BytesIO(tar)) as t:
        t.extractall(dest, filter=keep)
    # A symlink that leaves the repo (All.bib -> refdb/All.bib) is resolved in the local clone
    # and copied when it is a file; links to folders (numbered paper folders) are skipped.
    for name in outside:
        src = Path(repo) / name
        if src.is_file() and src.stat().st_size < 100_000_000:
            (dest / name).parent.mkdir(parents=True, exist_ok=True)
            shutil.copy(src.resolve(), dest / name)


LABELS_PREAMBLE = r"""\usepackage[right]{showlabels}
\usepackage{graphicx}
\renewcommand{\showlabelfont}{\tiny\ttfamily}
\newlength{\zlmargin}
\AtBeginDocument{\setlength{\zlmargin}{\dimexpr\paperwidth-1in-\hoffset-\oddsidemargin-\textwidth-\marginparsep-14pt-3mm\relax}}
\newsavebox{\zlbox}
% 14pt further out than showlabels puts them, beyond the right-hand line numbers; long names shrink to fit
% showlabels' margin text, given the raw label name: 14pt further out than showlabels puts it,
% beyond the right-hand line numbers. Too long: break after the first colon
% (prop: / trunc-uniform-Cp); shrink only if it still does not fit.
\makeatletter
\def\zl@split#1:#2\zl@end{\begin{tabular}[t]{@{}l@{}}\detokenize{#1}:\\\detokenize{#2}\end{tabular}}
\def\SL@margintext#1{\hspace*{14pt}%
  \edef\zl@name{\SL@prlabelname{#1}}% resolves amsmath's \df@label too
  \sbox{\zlbox}{\normalfont\showlabelfont\zl@name}%
  \ifdim\wd\zlbox>\zlmargin
    \edef\zl@tmp{\noexpand\in@{:}{\zl@name}}\zl@tmp
    \ifin@\sbox{\zlbox}{\normalfont\showlabelfont\expandafter\zl@split\zl@name\zl@end}\fi
  \fi
  % \smash: a two-line label must not add height to its line, or the page breaks move
  \smash{\ifdim\wd\zlbox>\zlmargin\resizebox{\zlmargin}{!}{\usebox{\zlbox}}\else\usebox{\zlbox}\fi}}
\makeatother
"""
# line numbers small, on the right next to the text: the left margin is often taken by a
# paper's own notes (some papers draw marks just left of each theorem head)
LINENO_PREAMBLE = r"""\usepackage[right]{lineno}
\renewcommand{\linenumberfont}{\normalfont\tiny\sffamily}
\setlength{\linenumbersep}{3pt}
"""


def annotate(tex: Path, lineno: bool = True, labels: bool = False) -> None:
    """In the build copy only: line numbers (left margin) and \\label names (right margin),
    so a reader can cite `v3, L:moment-bound, p. 12 l. 340`."""
    if not (lineno or labels):
        return
    s = tex.read_text()
    i = s.find("\\begin{document}")
    if i < 0:
        raise ZlError(f"{tex.name}: no \\begin{{document}}", EXIT_BUILD)
    j = i + len("\\begin{document}")
    pre = (LINENO_PREAMBLE if lineno else "") + (LABELS_PREAMBLE if labels else "")
    post = "\n\\linenumbers\n" if lineno else ""
    tex.write_text(s[:i] + pre + s[i:j] + post + s[j:])


def build_main(repo: str, entry: dict, sha: str, base: Path, lineno: bool,
               labels: bool) -> tuple[Path, list[str]]:
    """Extract sha and compile the manuscript; returns (build folder, notes).

    If the build fails only because of showlabels, it is rebuilt without labels and says so.
    """
    main, rundir = entry["main"], rundir_of(entry)
    notes: list[str] = []
    for attempt_labels in ([labels, False] if labels else [False]):
        build = base / "build"
        if build.exists():
            shutil.rmtree(build)
        extract(repo, sha, build, entry.get("paths"))
        if not (build / main).exists():
            raise ZlError(f"{main} is not in {sha[:12]}", EXIT_USAGE)
        annotate(build / main, lineno, attempt_labels)
        log(f"building {main} at {sha[:12]}{' with margin labels' if attempt_labels else ''} ...")
        ok, warnings, build_notes = latexmk(build, main, base / "build.log", rundir,
                                            extra=entry.get("latexmk_args", []))
        if ok:
            if labels and not attempt_labels:
                notes.append("margin labels could not be shown for this paper (showlabels failed)")
            notes += build_notes
            if warnings:
                notes.append(f"{len(warnings)} undefined reference or citation warning(s) in the build")
            return build, notes
    raise ZlError(f"LaTeX build failed; log: {base / 'build.log'}", EXIT_BUILD)


def rundir_of(entry: dict) -> str:
    """Where the author runs LaTeX, relative to the repo root: papers.toml `rundir`,
    else the manuscript's own folder."""
    return os.path.normpath(entry.get("rundir", str(Path(entry["main"]).parent)))


def product(folder: Path, main: str, rundir: str, ext: str) -> Path:
    """A file LaTeX writes (pdf, log, fls, bbl): in the run folder, named after the manuscript."""
    return folder / rundir / (Path(main).stem + ext)


def latexmk(folder: Path, main: str, log: Path, rundir: str,
            force: bool = False, extra: list[str] | None = None) -> tuple[bool, list[str], list[str]]:
    """Returns (ok, undefined-reference warnings, notes).

    extra: papers.toml `latexmk_args`, passed before the file name (e.g. a -usepretex hook).

    latexmk -f carries on past a BibTeX complaint (a duplicate entry in extra.bib), as the
    author's own build does; a TeX error ("! ...") still fails it unless force.
    """
    with open(log, "w") as fh:
        r = subprocess.run(["latexmk", "-pdf", "-interaction=nonstopmode", "-f",
                            "-recorder", *(extra or []), os.path.relpath(main, rundir)], cwd=folder / rundir,
                           stdout=fh, stderr=subprocess.STDOUT)
    texlog = product(folder, main, rundir, ".log")
    text = texlog.read_text(errors="replace") if texlog.exists() else ""
    warnings = sorted(set(re.findall(r"LaTeX Warning: (?:Reference|Citation) `[^']+' (?:on page \d+ )?undefined", text)))
    pdf_ok = product(folder, main, rundir, ".pdf").exists()
    tex_errors = len(re.findall(r"^! ", text, re.M))
    notes = []
    blg = product(folder, main, rundir, ".blg")
    if blg.exists() and (m := re.search(r"\(There (?:was|were) (\d+) error", blg.read_text(errors="replace"))):
        notes.append(f"BibTeX reported {m.group(1)} error(s) (see the .blg); the build went on, as the author's does")
    if force:
        return pdf_ok, warnings, notes
    return pdf_ok and tex_errors == 0, warnings, notes


DEFINERS = re.compile(r"^\\(newcommand|renewcommand|providecommand|DeclareRobustCommand|DeclareMathOperator\*?|"
                      r"newif|definecolor|newenvironment)\b\*?\s*\{?\\?([A-Za-z@]+)")


def old_only_definitions(old_tex: str, new_tex: str) -> str:
    """One-line definitions from the old preamble whose names the new preamble lacks.

    latexdiff keeps the new preamble, so text deleted since the old version can call a macro
    that no longer exists (e.g. a \\rev macro removed since). Re-declare those, without overriding anything.
    """
    def preamble(t: str) -> str:
        return t.split("\\begin{document}", 1)[0]
    new_names = {m.group(2) for line in preamble(new_tex).splitlines() if (m := DEFINERS.match(line.strip()))}
    out = []
    for line in preamble(old_tex).splitlines():
        m = DEFINERS.match(line.strip())
        if not m or m.group(2) in new_names or line.count("{") != line.count("}"):
            continue
        kind, name, text = m.group(1), m.group(2), line.strip()
        if kind in ("newcommand", "renewcommand", "DeclareRobustCommand"):
            text = text.replace("\\" + kind, "\\providecommand", 1)
        elif kind == "newenvironment":
            text = f"\\makeatletter\\@ifundefined{{{name}}}{{{text}}}{{}}\\makeatother"
        elif kind.startswith("DeclareMathOperator") or kind == "newif":
            text = f"\\makeatletter\\@ifundefined{{{name}}}{{{text}}}{{}}\\makeatother"
        out.append(text)
    return "\n".join(out)


def source_zip(repo: str, sha: str, build: Path, main: str, out: Path, rundir: str) -> list[str]:
    """Zip the files the build read that git tracks (exact git bytes), plus the .bbl."""
    tracked = set(git(repo, "ls-tree", "-r", "--name-only", sha).splitlines())
    fls = product(build, main, rundir, ".fls")
    here = Path(rundir)  # relative paths in the .fls and in \bibliography are from the run folder
    used = set()
    for line in fls.read_text(errors="replace").splitlines():
        if line.startswith("INPUT "):
            p = line[6:].strip()
            rel = os.path.relpath(p, build) if os.path.isabs(p) else os.path.normpath(here / p)
            if rel in tracked:
                used.add(rel)
    used.add(main)
    for bib in re.findall(r"\\bibliography\{([^}]*)\}", (build / main).read_text(errors="replace")):
        for b in bib.split(","):
            name = os.path.normpath(here / (b.strip() + ("" if b.strip().endswith(".bib") else ".bib")))
            # a tracked symlink to a file outside the repo (All.bib -> refdb) was not extracted
            if name in tracked and (build / name).is_file() and os.path.getsize(build / name) < 2_000_000:
                used.add(name)
    files = sorted(used)
    git(repo, "archive", "--format=zip", "-o", str(out), sha, "--", *files)
    bbl = product(build, main, rundir, ".bbl")
    bbl_rel = os.path.relpath(bbl, build)
    if bbl.exists() and bbl_rel not in used:
        with zipfile.ZipFile(out, "a") as z:
            z.write(bbl, bbl_rel)
        files.append(bbl_rel + " (generated)")
    return files


def build_diff(repo: str, old: str, new: str, main: str, base: Path, lineno: bool,
               paths: list[str] | None, rundir: str, labels: bool = False,
               latexmk_args: list[str] | None = None, old_main: str | None = None,
               old_paths: list[str] | None = None) -> tuple[Path | None, str]:
    """old_main/old_paths: where the manuscript was at `old` (the base version's record), when
    the paper has moved since; default: the current main and paths."""
    if old_main is None:
        old_main, old_paths = main, paths
    oldd, newd = base / "old", base / "diff"
    extract(repo, old, oldd, old_paths)
    extract(repo, new, newd, paths)
    r = subprocess.run(["latexdiff", "--flatten", "--math-markup=coarse", "--allow-spaces",
                        str(oldd / old_main), str(newd / main)], capture_output=True, text=True,
                       cwd=newd / rundir)
    if r.returncode or not r.stdout.strip():
        return None, f"latexdiff failed: {r.stderr.strip().splitlines()[-1] if r.stderr.strip() else 'no output'}"
    dmain = str(Path(main).with_name(Path(main).stem + "-diff.tex"))
    text = r.stdout
    extra = old_only_definitions((oldd / old_main).read_text(errors="replace"),
                                 (newd / main).read_text(errors="replace"))
    if extra:
        i = text.find("\\begin{document}")
        text = text[:i] + "% zl: definitions only the old version had\n" + extra + "\n" + text[i:]
    (newd / dmain).write_text(text)
    annotate(newd / dmain, lineno, labels)
    ok, _, _ = latexmk(newd, dmain, base / "diff-build.log", rundir, force=True, extra=latexmk_args)
    if not ok:
        return None, f"the latexdiff file did not compile (log {base / 'diff-build.log'})"
    dlog = product(newd, dmain, rundir, ".log").read_text(errors="replace")
    errors = len(re.findall(r"^! ", dlog, re.M))
    why = f"the diff PDF had {errors} LaTeX error(s); some marked passages may render imperfectly" if errors else ""
    return product(newd, dmain, rundir, ".pdf"), why


@dataclass
class Plan:
    alias: str
    entry: dict
    sha: str
    ref: str
    version: int
    since: str | None
    since_label: str | None
    channel: str
    topic: str
    files: list[Path] = field(default_factory=list)
    notes: list[str] = field(default_factory=list)
    body: str = ""


def cmd_paper_circulate(args):
    entry = paper(args.alias)
    repo, main = entry["repo"], entry["main"]
    if not args.no_fetch:
        git(repo, "fetch", "--quiet", "origin")
    ref = args.ref or entry["ref"]
    sha = git(repo, "rev-parse", "--verify", f"{ref}^{{commit}}").strip()
    hist = load_history(args.alias)
    version = args.version or (hist[-1]["version"] + 1 if hist else 1)
    if args.since:
        since = git(repo, "rev-parse", "--verify", f"{args.since}^{{commit}}").strip()
        since_label = args.since
    elif hist and not args.no_diff:
        since, since_label = hist[-1]["sha"], f"v{hist[-1]['version']}"
    else:
        since, since_label = None, None
    # where the manuscript was at the diff base: the last version's record says, when the base is
    # that version (records before zl 0.9.0 have no main: assume it has not moved); --since REF
    # takes the current main and paths
    base_rec = hist[-1] if hist and not args.since else {}
    since_main = base_rec.get("main") or main
    since_paths = base_rec["paths"] if "main" in base_rec else entry.get("paths")
    if args.no_diff:
        since = since_label = None
    channel = args.channel or entry["channel"]
    stamp = now().date().isoformat()
    topic = args.topic or f"draft v{version} ({stamp})"
    plan = Plan(args.alias, entry, sha, ref, version, since, since_label, channel, topic)

    base = work_dir() / f"{args.alias}-v{version}-{sha[:8]}"
    if base.exists():
        shutil.rmtree(base)
    labels = entry["labels"] and not args.no_labels  # papers.toml labels = false, or one post
    build, build_notes = build_main(repo, entry, sha, base, not args.no_lineno, labels)
    plan.notes += build_notes
    labels = labels and not any(n.startswith("margin labels could not") for n in build_notes)
    stem = f"{args.alias}-v{version}"
    out = base / "out"
    out.mkdir()
    pdf = out / f"{stem}.pdf"
    shutil.copy(product(build, main, rundir_of(entry), ".pdf"), pdf)
    plan.files.append(pdf)
    zpath = out / f"{stem}-source.zip"
    source_zip(repo, sha, build, main, zpath, rundir_of(entry))
    plan.files.append(zpath)
    if since:
        if since == sha:
            plan.notes.append(f"no changes since {since_label}: diff skipped")
        else:
            log(f"building the diff against {since_label} ({since[:12]}) ...")
            if subprocess.run(["git", "-C", repo, "cat-file", "-e", f"{since}:{since_main}"],
                              capture_output=True).returncode:
                dpdf, why = None, (f"{since_main} is not in {since_label}; "
                                   f"--since a commit that has it gives the diff")
            else:
                dpdf, why = None, ""
            try:  # a diff that cannot be built is a note, never the end of the circulation
                if not why:
                    dpdf, why = build_diff(repo, since, sha, main, base, not args.no_lineno,
                                           entry.get("paths"), rundir_of(entry), labels,
                                           entry.get("latexmk_args"), since_main, since_paths)
            except (ZlError, OSError) as e:
                dpdf, why = None, str(e).strip().splitlines()[-1] if str(e).strip() else type(e).__name__
            if dpdf:
                if why:
                    plan.notes.append(why)
                target = out / f"{stem}-diff-{re.sub(r'[^A-Za-z0-9._-]', '_', since_label)}.pdf"
                shutil.copy(dpdf, target)
                plan.files.append(target)
            else:
                plan.notes.append(f"no diff PDF: {why}")

    commits = None
    if since and since != sha:
        commits = int(git(repo, "rev-list", "--count", f"{since}..{sha}").strip())
    note = Path(args.note_file).read_text().strip() if args.note_file else (args.note or "").strip()
    # plain (--plain or papers.toml post_style = "plain"): the title, the note and the files only;
    # the record below keeps sha, ref and date all the same, and build notes go to the terminal
    plain = args.plain or entry.get("post_style") == "plain"
    lines = [f"**{entry['title']}: draft v{version}**" + ("" if plain else "  ")]
    if not plain:
        lines.append(f"git `{sha[:12]}` ({ref}), built {stamp}")
        if since_label:
            lines.append(f"Changes since {since_label} (`{since[:12]}`): {commits} commit(s)."
                         if commits is not None else f"No changes since {since_label}.")
    if note:
        lines += ["", note]
    if plain:
        for n in plan.notes:
            log(f"note (not in the plain post): {n}")
    else:
        lines += ["", cite_hint(f"v{version}", not args.no_lineno)]
        lines += [f"_{n}_" for n in plan.notes]
    plan.body = "\n".join(lines)

    preview(plan)
    result = {"alias": args.alias, "version": version, "sha": sha, "ref": ref, "channel": channel,
              "topic": topic, "since": since, "files": [str(f) for f in plan.files],
              "workdir": str(base), "posted": False, "messageId": None, "url": None}
    if args.dry_run:
        log(f"dry run: nothing posted; files are in {out}")
        return emit_circulate(result, args)
    c, data, url, ups = confirm_and_post(plan, args, f"Post draft v{version} to #{channel} > {topic}?")
    record = {"version": version, "sha": sha, "ref": ref, "since": since, "time": now().isoformat(timespec="seconds"),
              "channel": channel, "topic": topic, "messageId": data["id"], "url": url,
              "main": main, "paths": entry.get("paths"),
              "files": [{"name": u["name"], "size": u["size"], "sha256": u["sha256"]} for u in ups]}
    if channel == entry["channel"]:  # a post elsewhere (--channel) is a trial, not a version
        hist.append(record)
        state_dir().mkdir(parents=True, exist_ok=True)
        history_file(args.alias).write_text(json.dumps(hist, indent=2) + "\n")
    else:
        log(f"posted to #{channel}, not the paper's channel: not recorded as a version")
    result.update(posted=True, messageId=data["id"], url=url)
    emit_circulate(result, args)


def cite_hint(version: str, lineno: bool) -> str:
    """The one line that tells readers how to point at a spot in this PDF, in plain words: coauthors
    comment as in a referee report, and line numbers are only an extra when the PDF has them
    (Le, 2026-12-10: "Don't make them overwhelmed by the techniques")."""
    if lineno:
        return (f"Point to a spot any way you like (page, equation, lemma), or by the line numbers "
                f'in the margin, e.g. "{version}, line 340".')
    return "Point to a spot any way you like (page, equation, lemma)."


def ask(question: str, args, what: str = "post") -> None:
    """Go on only with --yes, or a typed yes on a terminal."""
    if args.yes:
        return
    if not sys.stdin.isatty():
        raise ZlError(f"refusing to {what} without --yes when not on a terminal", EXIT_USAGE)
    ans = input(f"{question} [y/N] ")
    if ans.strip().lower() not in ("y", "yes"):
        raise ZlError("cancelled", EXIT_USAGE)


def confirm_and_post(plan: Plan, args, question: str) -> tuple[Client, dict, str, list[dict]]:
    """Ask (or --yes), upload the files and post; returns (client, response, url, uploads)."""
    ask(question, args)
    c = Client()
    cid = find_channel(c, plan.channel)["stream_id"]
    ups = [c.upload(f) for f in plan.files]
    content = plan.body + "\n\n" + "\n".join(attachment_line(u) for u in ups)
    data = c.post("messages", type="stream", to=plan.channel, topic=plan.topic, content=content)
    return c, data, message_url(c.site, cid, plan.channel, plan.topic, data["id"]), ups


def cmd_paper_snapshot(args):
    """A frozen PDF of the current text, posted into the topic under discussion; not a version."""
    entry = paper(args.alias)
    repo = entry["repo"]
    if not args.no_fetch:
        git(repo, "fetch", "--quiet", "origin")
    ref = args.ref or entry["ref"]
    sha = git(repo, "rev-parse", "--verify", f"{ref}^{{commit}}").strip()
    channel = args.channel or entry["channel"]
    stamp = now().date().isoformat()
    plan = Plan(args.alias, entry, sha, ref, 0, None, None, channel, args.topic)
    base = work_dir() / f"{args.alias}-snapshot-{sha[:8]}"
    if base.exists():
        shutil.rmtree(base)
    labels = entry["labels"] and not args.no_labels  # papers.toml labels = false, or one post
    build, notes = build_main(repo, entry, sha, base, not args.no_lineno, labels)
    labels = labels and not any(n.startswith("margin labels could not") for n in notes)
    out = base / "out"
    out.mkdir()
    pdf = out / f"{args.alias}-snapshot-{sha[:8]}.pdf"
    shutil.copy(product(build, entry["main"], rundir_of(entry), ".pdf"), pdf)
    plan.files.append(pdf)
    lines = [f"**{entry['title']}: snapshot `{sha[:8]}`**  ",
             f"git `{sha[:12]}` ({ref}), built {stamp}. A frozen copy of the current text for this "
             f"discussion, not a circulated version."]
    if args.note:
        lines += ["", args.note.strip()]
    lines += ["", cite_hint(f"snapshot {sha[:8]}", not args.no_lineno)]
    lines += [f"_{n}_" for n in notes]
    plan.body = "\n".join(lines)
    preview(plan)
    result = {"alias": args.alias, "sha": sha, "ref": ref, "channel": channel, "topic": args.topic,
              "files": [str(f) for f in plan.files], "workdir": str(base),
              "posted": False, "messageId": None, "url": None}
    if args.dry_run:
        log(f"dry run: nothing posted; the PDF is {pdf}")
    else:
        _, data, url, _ = confirm_and_post(plan, args, f"Post snapshot {sha[:8]} to #{channel} > {args.topic}?")
        result.update(posted=True, messageId=data["id"], url=url)
    emit(result, args, ["alias", "sha", "channel", "topic", "posted", "url", "workdir"])


def emit_circulate(result: dict, args) -> None:
    emit(result, args, ["alias", "version", "sha", "channel", "topic", "posted", "url", "workdir"])


def preview(plan: Plan) -> None:
    log(f"channel: #{plan.channel}")
    log(f"topic:   {plan.topic}")
    for f in plan.files:
        log(f"file:    {f.name}  ({f.stat().st_size:,} bytes)")
    log("message:")
    for line in plan.body.splitlines():
        log("  | " + line)


def log(msg: str) -> None:
    print(msg, file=sys.stderr)


# ---------------------------------------------------------------- command table

J = "json"  # marker: the command takes --json/--jq with these fields


@dataclass
class Cmd:
    noun: str
    verb: str
    handler: Callable
    summary: str
    args: list[tuple[tuple, dict]] = field(default_factory=list)
    fields: list[str] | None = None


PAPER_ALIAS = (("alias",), {"help": "paper alias from papers.toml (zl paper list)"})
CHANNEL = (("channel",), {"help": "channel name or id"})

COMMANDS = [
    Cmd("auth", "status", cmd_auth_status, "Show who zl is logged in as",
        fields=["site", "email", "name", "userId", "role", "bot", "config"]),
    Cmd("channel", "list", cmd_channel_list, "List the channels you are subscribed to",
        fields=["id", "name", "description", "private", "folder"]),
    Cmd("channel", "view", cmd_channel_view, "Show one channel", [CHANNEL],
        fields=["id", "name", "description", "private", "folder", "subscribers", "historyPublic",
                "canPost"]),
    Cmd("channel", "export", cmd_channel_export,
        "Write a channel's whole discussion as Markdown, topic by topic (--json for raw rows)",
        [CHANNEL, (("-t", "--topic"), {"help": "only this topic"}),
         (("-o", "--output"), {"help": "write to this file instead of stdout"}),
         (("--files",), {"metavar": "DIR", "help": "download attached files into DIR and link them relatively"})],
        fields=["id", "time", "sender", "topic", "content", "reactions"]),
    Cmd("topic", "list", cmd_topic_list, "List a channel's topics, newest first",
        [CHANNEL, (("-L", "--limit"), {"type": int, "default": 30, "help": "at most this many (30)"})],
        fields=["name", "lastMessageId"]),
    Cmd("message", "list", cmd_message_list, "List recent messages in a channel or topic",
        [CHANNEL, (("-t", "--topic"), {"help": "only this topic"}),
         (("-L", "--limit"), {"type": int, "default": 20, "help": "at most this many (20)"})],
        fields=["id", "time", "sender", "senderEmail", "channel", "topic", "content"]),
    Cmd("message", "send", cmd_message_send, "Post a message, with attachments, to a channel topic",
        [CHANNEL, (("-t", "--topic"), {"required": True, "help": "topic to post in"}),
         (("-b", "--body"), {"help": "message text (Zulip Markdown, $$math$$)"}),
         (("-F", "--body-file"), {"help": "read the text from a file, - for stdin"}),
         (("-a", "--attach"), {"action": "append", "metavar": "FILE", "help": "attach a file (repeatable)"}),
         (("--dry-run",), {"action": "store_true",
                           "help": "render through the server and report math and list problems; post nothing"})],
        fields=["id", "channel", "topic", "url", "attachments", "rendered", "problems"]),
    Cmd("user", "list", cmd_user_list, "List the organization's users",
        fields=["id", "name", "email", "role", "bot", "active"]),
    Cmd("invite", "list", cmd_invite_list,
        "List pending invitations (email, role, expiry; never the links)",
        fields=["id", "email", "role", "invitedAt", "expires", "invitedBy", "reusable"]),
    Cmd("invite", "create", cmd_invite_create,
        "Email invitations: guests in the named channels only, unless --member or --default-channels",
        [(("emails",), {"nargs": "+", "metavar": "EMAIL", "help": "addresses to invite"}),
         (("-c", "--channel"), {"action": "append", "required": True, "metavar": "CHANNEL",
                                "help": "a channel they join (repeatable; name or id)"}),
         (("--member",), {"action": "store_true",
                          "help": "invite as member, who can open every public channel (default: guest)"}),
         (("--default-channels",), {"action": "store_true",
                                    "help": "also join the organization's default channels (default: no)"}),
         (("--expires-days",), {"type": int, "metavar": "N", "help": "link valid N days (server default)"}),
         (("--dry-run",), {"action": "store_true", "help": "show what would be sent; invite nobody"}),
         (("-y", "--yes"), {"action": "store_true", "help": "send without asking"})],
        fields=["id", "email", "role", "expires"]),
    Cmd("file", "upload", cmd_file_upload, "Upload files and print their links",
        [(("files",), {"nargs": "+", "metavar": "FILE", "help": "files to upload"})],
        fields=["name", "url", "size", "sha256"]),
    Cmd("paper", "list", cmd_paper_list, "List the papers zl can circulate",
        fields=["alias", "title", "channel", "repo", "main", "ref", "lastVersion", "lastCirculated"]),
    Cmd("paper", "history", cmd_paper_history, "List a paper's circulated versions", [PAPER_ALIAS],
        fields=["version", "sha", "ref", "time", "channel", "topic", "messageId", "url", "main", "paths"]),
    Cmd("paper", "circulate", cmd_paper_circulate,
        "Build a draft (PDF with line numbers, source zip, latexdiff) and post it in a new topic",
        [PAPER_ALIAS,
         (("-r", "--ref"), {"help": "git ref to circulate (papers.toml ref, else origin/master)"}),
         (("-s", "--since"), {"help": "diff against this ref (default: the last circulated version)"}),
         (("-n", "--note"), {"help": "what changed, in a sentence or a list"}),
         (("-N", "--note-file"), {"help": "read the note from a file"}),
         (("-c", "--channel"), {"help": "post here instead (a trial: not recorded as a version)"}),
         (("--topic",), {"help": "topic name (default: draft vN (DATE))"}),
         (("--version",), {"type": int, "help": "version number (default: last + 1)"}),
         (("--no-diff",), {"action": "store_true", "help": "skip the latexdiff PDF"}),
         (("--no-lineno",), {"action": "store_true", "help": "do not add line numbers"}),
         (("--no-labels",), {"action": "store_true",
                              "help": "do not print label names in the margin (also papers.toml labels = false)"}),
         (("--plain",), {"action": "store_true",
                         "help": "post only the title, your note and the files (also papers.toml "
                                 "post_style = \"plain\")"}),
         (("--no-fetch",), {"action": "store_true", "help": "do not git fetch first"}),
         (("--dry-run",), {"action": "store_true", "help": "build and preview; post nothing"}),
         (("-y", "--yes"), {"action": "store_true", "help": "post without asking"})],
        fields=["alias", "version", "sha", "ref", "channel", "topic", "since", "files", "workdir",
                "posted", "messageId", "url"]),
    Cmd("paper", "snapshot", cmd_paper_snapshot,
        "Post a frozen PDF of the current text into a discussion topic (not a version)",
        [PAPER_ALIAS,
         (("-t", "--topic"), {"required": True, "help": "the topic under discussion"}),
         (("-r", "--ref"), {"help": "git ref (papers.toml ref, else origin/master)"}),
         (("-n", "--note"), {"help": "a line to add, for example what to look at"}),
         (("-c", "--channel"), {"help": "post here instead of the paper's channel"}),
         (("--no-lineno",), {"action": "store_true", "help": "do not add line numbers"}),
         (("--no-labels",), {"action": "store_true",
                              "help": "do not print label names in the margin (also papers.toml labels = false)"}),
         (("--no-fetch",), {"action": "store_true", "help": "do not git fetch first"}),
         (("--dry-run",), {"action": "store_true", "help": "build and preview; post nothing"}),
         (("-y", "--yes"), {"action": "store_true", "help": "post without asking"})],
        fields=["alias", "sha", "ref", "channel", "topic", "files", "workdir", "posted", "messageId", "url"]),
]

SHORTCUTS = {"circulate": ("paper", "circulate"), "snapshot": ("paper", "snapshot"),
             "send": ("message", "send")}
NOUN_HELP = {
    "auth": "Show the account zl uses",
    "channel": "List and view channels",
    "topic": "List topics in a channel",
    "message": "Read and post messages",
    "user": "List users",
    "invite": "List and send invitations",
    "file": "Upload files",
    "paper": "Circulate paper drafts for discussion",
}
TOPICS = {
    "exit-codes": lambda: "\n".join(f"  {c}  {d}" for c, d in EXIT_CODES),
    "json": lambda: "\n".join(f"  {c.noun} {c.verb}: {','.join(c.fields)}" for c in COMMANDS if c.fields),
    "auth": lambda: (
        "  zl reads [api] email, key and site from $ZL_CONFIG or ~/.config/zl/zuliprc\n"
        "  (mode 600). Get the file from Zulip: Personal settings > Account & privacy >\n"
        "  API key > Download zuliprc, or from a bot's card under Settings > Bots."),
    "environment": lambda: (
        "  ZL_CONFIG    credentials file (default ~/.config/zl/zuliprc)\n"
        "  ZL_PAPERS    paper table (default ~/.config/zl/papers.toml)\n"
        "  ZL_STATE     circulation history directory (default ~/.local/share/zl/circulations)\n"
        "  ZL_WORK      build directory (default ~/.cache/zl/circulate)\n"
        "  ZL_FORCE_TTY=1  print the terminal format even when piped"),
}


def overview() -> str:
    lines = ["usage: zl <noun> <verb> [flags]", "", "Commands:"]
    nouns = list(dict.fromkeys(c.noun for c in COMMANDS))
    for n in nouns:
        lines.append(f"  {n:<10}{NOUN_HELP[n]}")
    lines += ["", "Shortcuts:"]
    for s, (n, v) in SHORTCUTS.items():
        lines.append(f"  {s:<10}zl {n} {v}")
    lines += ["", "Other:", "  completion  zl completion zsh", "  help        zl help <topic>: " + ", ".join(TOPICS),
              "", "Flags:", "  -h, --help     help for any command", "  --version      print the version",
              "", "Every list and view takes --json FIELDS and --jq EXPR (zl help json)."]
    return "\n".join(lines)


def noun_help(noun: str) -> str:
    lines = [f"usage: zl {noun} <verb> [flags]", "", f"{NOUN_HELP[noun]}.", "", "Verbs:"]
    for c in COMMANDS:
        if c.noun == noun:
            lines.append(f"  {c.verb:<10}{c.summary}")
    return "\n".join(lines)


def parser_for(c: Cmd) -> argparse.ArgumentParser:
    p = argparse.ArgumentParser(prog=f"zl {c.noun} {c.verb}", description=c.summary)
    for flags, kw in c.args:
        p.add_argument(*flags, **kw)
    if c.fields:
        p.add_argument("--json", nargs="?", const="", metavar="FIELDS",
                       help="print JSON with these comma-separated fields; alone, list them and exit 2")
        p.add_argument("-q", "--jq", metavar="EXPR", help="filter the JSON with jq (needs --json)")
    return p


def completion_zsh() -> str:
    nouns = list(dict.fromkeys(c.noun for c in COMMANDS))
    out = ["#compdef zl", "# generated by `zl completion zsh`; do not edit", "", "_zl() {",
           "  local -a nouns", "  nouns=("]
    out += [f"    '{n}:{NOUN_HELP[n]}'" for n in nouns]
    out += [f"    '{s}:zl {n} {v}'" for s, (n, v) in SHORTCUTS.items()]
    out += ["    'completion:print a shell completion script'", "    'help:help topics'", "  )",
            "  if (( CURRENT == 2 )); then _describe 'command' nouns; return; fi",
            "  local key=$words[2]"]
    for short, (n, v) in SHORTCUTS.items():
        out.append(f"  [[ $key == {short} ]] && key={n} && words=(zl {n} {v} ${{words[3,-1]}}) && (( CURRENT++ ))")
    out += ["  case $key in"]
    for n in nouns:
        verbs = [c for c in COMMANDS if c.noun == n]
        out.append(f"    {n})")
        out.append("      if (( CURRENT == 3 )); then")
        out.append("        local -a verbs; verbs=(" + " ".join(f"'{c.verb}:{c.summary.replace(chr(39), '')}'" for c in verbs) + ")")
        out.append("        _describe 'verb' verbs; return")
        out.append("      fi")
        out.append("      case $words[3] in")
        for c in verbs:
            specs = []
            for flags, kw in c.args:
                if not flags[0].startswith("-"):
                    continue
                takes = kw.get("action") not in ("store_true",)
                h = kw.get("help", "").replace("'", "").replace("[", "(").replace("]", ")").replace(":", " ")
                arg = ":value:_files" if takes and flags[-1] in ("--attach", "--body-file", "--note-file", "--output", "--files") else (":value:" if takes else "")
                names = "{" + ",".join(flags) + "}" if len(flags) > 1 else flags[0]
                excl = "(" + " ".join(flags) + ")" if len(flags) > 1 else ""
                specs.append(f"'{excl}'{names}'[{h}]{arg}'" if excl else f"'{names}[{h}]{arg}'")
            if c.fields:
                specs.append(f"'--json[JSON output]:fields:_values -s , field {' '.join(c.fields)}'")
                specs.append("'(-q --jq)'{-q,--jq}'[jq filter]:expr:'")
            if c.noun == "paper" and c.verb in ("circulate", "history", "snapshot"):
                specs.append("'1:paper:(" + "${(f)\"$(zl paper list --jq '.[].alias' --json alias 2>/dev/null)\"}" + ")'")
            if c.noun == "file":
                specs.append("'*:file:_files'")
            out.append(f"        {c.verb}) _arguments -s " + " ".join(specs) + " ;;")
        out.append("      esac ;;")
    out += ["    completion) _values 'shell' zsh ;;", f"    help) _values 'topic' {' '.join(TOPICS)} ;;",
            "  esac", "}", "", '_zl "$@"', ""]
    return "\n".join(out)


def main(argv: list[str]) -> int:
    if not argv or argv[0] in ("-h", "--help"):
        print(overview())
        return EXIT_OK
    if argv[0] == "--version":
        print(f"zl {VERSION}")
        return EXIT_OK
    if argv[0] == "help":
        if len(argv) == 1:
            print(overview())
            return EXIT_OK
        if argv[1] in TOPICS:
            print(TOPICS[argv[1]]())
            return EXIT_OK
        print(f"unknown help topic {argv[1]!r}; topics: {', '.join(TOPICS)}", file=sys.stderr)
        return EXIT_USAGE
    if argv[0] == "completion":
        if argv[1:] != ["zsh"]:
            print("usage: zl completion zsh", file=sys.stderr)
            return EXIT_USAGE
        print(completion_zsh(), end="")
        return EXIT_OK
    if argv[0] in SHORTCUTS:
        argv = list(SHORTCUTS[argv[0]]) + argv[1:]
    noun = argv[0]
    if noun not in NOUN_HELP:
        print(f"unknown command {noun!r}\n\n{overview()}", file=sys.stderr)
        return EXIT_USAGE
    if len(argv) == 1 or argv[1] in ("-h", "--help"):
        print(noun_help(noun))
        return EXIT_OK
    cmd = next((c for c in COMMANDS if c.noun == noun and c.verb == argv[1]), None)
    if cmd is None:
        print(f"unknown verb {argv[1]!r} for {noun}\n\n{noun_help(noun)}", file=sys.stderr)
        return EXIT_USAGE
    try:
        args = parser_for(cmd).parse_args(argv[2:])
    except SystemExit as e:
        return EXIT_OK if e.code == 0 else EXIT_USAGE
    if cmd.fields:
        if args.json == "":
            # A usage error, as in gh: bare --json does nothing, and on a command that posts,
            # exit 0 would read as "posted".
            print("Specify one or more comma-separated fields for --json:", file=sys.stderr)
            print("\n".join(f"  {f}" for f in cmd.fields), file=sys.stderr)
            return EXIT_USAGE
        if args.json is not None:
            asked = [f.strip() for f in args.json.split(",") if f.strip()]
            bad = [f for f in asked if f not in cmd.fields]
            if bad:
                print(f"unknown JSON field(s): {', '.join(bad)}; available: {', '.join(cmd.fields)}", file=sys.stderr)
                return EXIT_USAGE
            args.json = asked
        elif args.jq:
            print("--jq needs --json", file=sys.stderr)
            return EXIT_USAGE
    try:
        cmd.handler(args)
        sys.stdout.flush()
    except ZlError as e:
        print(f"zl: {e}", file=sys.stderr)
        return e.code
    except KeyboardInterrupt:
        return EXIT_USAGE
    except BrokenPipeError:
        os.dup2(os.open(os.devnull, os.O_WRONLY), sys.stdout.fileno())
    return EXIT_OK


def cli() -> None:
    """Entry point for the installed `zl` command."""
    try:
        sys.exit(main(sys.argv[1:]))
    except BrokenPipeError:
        os.dup2(os.open(os.devnull, os.O_WRONLY), sys.stdout.fileno())
        sys.exit(EXIT_OK)


if __name__ == "__main__":
    try:
        sys.exit(main(sys.argv[1:]))
    except BrokenPipeError:
        os.dup2(os.open(os.devnull, os.O_WRONLY), sys.stdout.fileno())
        sys.exit(EXIT_OK)
