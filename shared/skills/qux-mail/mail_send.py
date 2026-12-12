"""Send mail through AWS SES: build a draft, edit it, show it, send it.

Ported from delphi's mail/lib/_send.py, split so that building a draft and sending one are
separate calls: `build` writes an edit, `draft` and `ids` read, `apply` sends, `delete` removes
a draft and `settle` clears one whose send was cut off.

A draft is a folder in the drafts folder named by its ID, a UUID made from the time it was
created (uuid7), so an ID is never used twice. It holds every edit, numbered from 1: K.eml, the
exact bytes SES gets, and K.json, its sending address, SES profile and region and destinations.
ID/K names one edit, and only the newest one can be sent, so what goes is what was shown.

`apply` creates the file `sending` in the folder before it calls SES, which only one run can
do, so a crash or a retry cannot send the draft twice. On success it appends one line to the
sent log and removes the folder; on an SES refusal it removes `sending`.

Every per-domain value (SES profile, region, Bcc, Reply-To, List-Unsubscribe, name, deprecated)
comes from the sender config. Two flags change one: `bcc` adds addresses to the config's Bcc, and
`reply_to` replaces its Reply-To; no flag overrides the rest. The Bcc goes only in the SES
destinations, never in a header. No Message-ID is set: SES assigns
<ses_id@email.amazonses.com>, which the harvested Bcc copy also carries, so the mail store
files that one copy under the key the sent log records. Nothing here writes to the mail store.

No path lives here: the drafts folder (`drafts`), the sent log (`sent`), the sender config
(`senders`) and the mail store (`store`, read for reply threading) are arguments, and
mail_paths.py is their one home.
"""

import base64
import email.utils
import json
import mimetypes
import os
import re
import shutil
import subprocess
import tomllib
import uuid
from dataclasses import dataclass
from datetime import datetime
from email import policy
from email.message import EmailMessage
from email.parser import BytesParser
from urllib.parse import quote

import mail_store
from mail_store import Refusal

# The sender config is TOML: [defaults] and [domains."<domain>"] with profile, region, bcc,
# reply_to, list_unsubscribe, name ({domain} is substituted), deprecated.

# The default policy RFC 2047-encodes and folds a long Message-ID in In-Reply-To and
# References, which breaks threading. SMTP line endings, folded only past RFC 5322's 998.
POLICY = policy.SMTP.clone(max_line_length=998)

# The domain of every Message-ID SES assigns, so the manifest can record it at send time.
SES_MESSAGE_DOMAIN = "email.amazonses.com"

EDIT = re.compile(r"[1-9][0-9]*")
# The file in a draft's folder that says a send has started; it holds the edit being sent.
SENDING = "sending"
MAYBE_SENT = ("marked 'sending': an earlier send may have gone. Look for its Bcc copy, then settle the "
              "draft: `mail.py settle ID`")


@dataclass(frozen=True)
class Sender:
    """One sending domain's settings, read from the sender config."""

    address: str
    domain: str
    profile: str
    region: str
    bcc: str | None
    reply_to: str | None
    list_unsubscribe: str | None
    name: str | None


def _senders(senders):
    """The sender config at `senders`, parsed; a refusal when it is missing or malformed."""
    try:
        with senders.open("rb") as fh:
            return tomllib.load(fh)
    except FileNotFoundError as exc:
        raise Refusal(f"no sender config at {senders}") from exc
    except tomllib.TOMLDecodeError as exc:
        raise Refusal(f"{senders}: {exc}") from exc


def sender_settings(from_header, senders):
    """The settings for the From address's domain: its entry, then [defaults]."""
    address = email.utils.parseaddr(from_header)[1].lower()
    if "@" not in address:
        raise Refusal(f"--from {from_header!r} holds no address")
    domain = address.rsplit("@", 1)[1]
    config = _senders(senders)
    defaults = config.get("defaults", {})
    entry = config.get("domains", {}).get(domain)
    if entry is None:
        raise Refusal(f"{domain} is not a sending domain in {senders}; add it there to send")
    if entry.get("deprecated"):
        raise Refusal(f"{domain} is marked deprecated in {senders}; send from another domain")

    def setting(key):
        value = entry.get(key, defaults.get(key))
        return str(value).format(domain=domain) if value is not None else None

    profile, region = entry.get("profile"), setting("region")
    if not profile or not region:
        raise Refusal(f"{domain} has no SES profile or region in {senders}")
    for key in ("bcc", "reply_to"):
        if setting(key) is not None:
            _checked_addresses(f"sender config {senders}: {key}", [setting(key)])
    unsubscribe = setting("list_unsubscribe")
    if unsubscribe is not None:
        where = f"sender config {senders}: list_unsubscribe"
        if _checked_addresses(where, [unsubscribe]) != [unsubscribe]:
            raise Refusal(f"{where} {unsubscribe!r}: not one plain address")
    name = setting("name")
    if name is not None and _line_break(name):
        raise Refusal(f"sender config {senders}: name {name!r}: holds a line break")
    return Sender(address, domain, str(profile), region, setting("bcc"), setting("reply_to"),
                  unsubscribe, name)


def _bracketed(message_id):
    """A Message-ID in angle brackets, whitespace unfolded."""
    bare = " ".join(message_id.split()).strip("<>")
    return f"<{bare}>"


def sent_lines(sent):
    """Every line of the sent log, oldest first; none when nothing has been sent."""
    if not sent.exists():
        return []
    with sent.open(encoding="utf-8") as fh:
        return [json.loads(line) for line in fh if line.strip()]


def _thread(in_reply_to, sent, store):
    """(In-Reply-To, References) for a reply: from the sent log, then the store, then bare.

    References is the parent's own References with the parent's Message-ID appended, which
    is what a mail client builds, so the recipient sees one thread. The sent log goes first
    because it is one small file, while a store miss walks every stored message; a message
    this sender sent carries the same Message-ID and References in both.
    """
    wanted = mail_store.normalize_message_id(in_reply_to)
    for line in reversed(sent_lines(sent)):
        if mail_store.normalize_message_id(line["message_id"]) == wanted:
            prior = line["references"] or ""
            return line["message_id"], f"{prior} {line['message_id']}".strip()
    found = mail_store.resolve(in_reply_to, store)
    if found is not None:
        with found.open("rb") as fh:
            parent = BytesParser(policy=policy.compat32).parse(fh, headersonly=True)
        parent_id = _bracketed(str(parent["Message-ID"] or in_reply_to))
        prior = " ".join(str(parent["References"] or "").split())
        return parent_id, f"{prior} {parent_id}".strip()
    bare = _bracketed(in_reply_to)
    return bare, bare


def _addresses(values):
    """The addr-specs in header values, each value possibly holding several."""
    return [addr for _, addr in email.utils.getaddresses(values) if addr]


def _line_break(text):
    """Whether `text` holds a line break: any character str.splitlines breaks on (CR, LF, NEL,
    U+2028, U+2029 and the rest), the test the email policy itself makes."""
    return text != "".join(text.splitlines())


def _checked_addresses(where, values):
    """The addr-specs in `values`, each value possibly holding several; a refusal naming `where`
    the value came from (a flag, the sender config, a saved draft) when a value holds a line
    break or anything that does not parse as local@domain, so nothing is dropped or kept
    malformed without a word. Every sender and recipient address passes through here."""
    found = []
    for value in values:
        if not isinstance(value, str):
            raise Refusal(f"{where} {value!r}: not an address")
        if _line_break(value):
            raise Refusal(f"{where} {value!r}: holds a line break")
        parsed = [addr for _, addr in email.utils.getaddresses([value])]
        for addr in parsed:
            local, at, domain = addr.rpartition("@")
            if not (at and local and domain):
                raise Refusal(f"{where} {value!r}: not an address")
        found += parsed
    return found


def _unsubscribe_uri(address):
    """The mailto URI (RFC 6068) asking `address` to unsubscribe, its special characters encoded."""
    local, _, domain = address.rpartition("@")
    return f"mailto:{quote(local, safe='')}@{quote(domain, safe='')}?subject=unsubscribe"


def _make_private_dir(path):
    """Create `path` and any missing parent, each mode 700."""
    missing = []
    cursor = path
    while not cursor.exists():
        missing.append(cursor)
        cursor = cursor.parent
    for directory in reversed(missing):
        directory.mkdir(mode=0o700)
        directory.chmod(0o700)


def _write_private(path, data):
    """Write `path` atomically, mode 600."""
    tmp = path.with_name(f".{path.name}.tmp")
    fd = os.open(tmp, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
    with os.fdopen(fd, "wb") as fh:
        fh.write(data)
    tmp.chmod(0o600)
    os.replace(tmp, path)


def _append_private(path, line):
    """Append one line to `path`, creating it mode 600."""
    _make_private_dir(path.parent)
    fd = os.open(path, os.O_WRONLY | os.O_CREAT | os.O_APPEND, 0o600)
    with os.fdopen(fd, "a", encoding="utf-8") as fh:
        fh.write(line)
    path.chmod(0o600)


def parse_ref(text):
    """(ID, edit) of `ID/EDIT`, or (ID, None) of `ID`. The whole ID is needed: the start of one is
    its creation time, which another draft may share."""
    draft_id, slash, edit = text.partition("/")
    try:
        known = str(uuid.UUID(draft_id)) == draft_id
    except ValueError:
        known = False
    if not known or (slash and not EDIT.fullmatch(edit)):
        raise Refusal(f"{text!r} names no draft: give its ID, or ID/EDIT, as `mail.py draft` lists them")
    return draft_id, int(edit) if slash else None


def edits(drafts, draft_id):
    """The numbers of a draft's edits, ascending. An edit's .json is written last, so it is whole."""
    return sorted(int(p.stem) for p in (drafts / draft_id).glob("*.json")
                  if EDIT.fullmatch(p.stem) and p.with_suffix(".eml").exists())


def ids(drafts):
    """The IDs of the drafts in the folder, oldest first."""
    def is_draft(name):
        try:
            return bool(parse_ref(name)[0] and edits(drafts, name))
        except Refusal:
            return False

    return sorted(p.name for p in drafts.iterdir() if is_draft(p.name)) if drafts.is_dir() else []


def _meta_path(drafts, draft_id, edit):
    return drafts / draft_id / f"{edit}.json"


def _eml_path(drafts, draft_id, edit):
    return drafts / draft_id / f"{edit}.eml"


def _load(drafts, draft_id, edit):
    """(edit, sidecar, bytes) of one edit, the newest when `edit` is None; a refusal when there is none."""
    known = edits(drafts, draft_id)
    if not known:
        raise Refusal(f"no draft {draft_id} in {drafts}: it was sent or deleted, or never made")
    if edit is not None and edit not in known:
        raise Refusal(f"draft {draft_id} has no edit {edit}; its newest is {known[-1]}")
    edit = edit or known[-1]
    try:
        return (edit, json.loads(_meta_path(drafts, draft_id, edit).read_text(encoding="utf-8")),
                _eml_path(drafts, draft_id, edit).read_bytes())
    except FileNotFoundError as exc:
        raise Refusal(f"draft {draft_id} was sent or deleted just now") from exc


def _claim(drafts, draft_id, edit):
    """Mark the draft `sending`. Only one run can create the file, so only one goes on."""
    try:
        fd = os.open(drafts / draft_id / SENDING, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
    except FileExistsError as exc:
        raise Refusal(f"draft {draft_id} is {MAYBE_SENT}") from exc
    except FileNotFoundError as exc:
        raise Refusal(f"no draft {draft_id} in {drafts}: it was sent or deleted, or never made") from exc
    with os.fdopen(fd, "w", encoding="utf-8") as fh:
        fh.write(str(edit))


def _release(drafts, draft_id):
    (drafts / draft_id / SENDING).unlink()


def _remove(drafts, draft_id):
    """Remove a draft's whole folder. The rename takes it away in one step, so a crash cannot
    leave half a draft without its `sending` mark; what one leaves behind goes at the next removal."""
    (drafts / draft_id).rename(drafts / f".{draft_id}.gone")
    for folder in drafts.glob(".*.gone"):
        shutil.rmtree(folder, ignore_errors=True)


def _check_draft(drafts, draft_id, edit, meta, message):
    """Refuse an edit that is not the draft's newest, or that holds an address that fails the check
    in its sidecar or its headers: the sidecar's destinations are what SES sends to, and its From
    header is the sender."""
    newest = max(edits(drafts, draft_id), default=edit)
    if edit != newest:
        raise Refusal(f"edit {newest} is newer; show draft {draft_id}/{newest}")
    where = str(_meta_path(drafts, draft_id, edit))
    if len(_checked_addresses(f"{where}: from", [meta.get("from")])) != 1:
        raise Refusal(f"{where}: from {meta.get('from')!r}: holds more than one address")
    for field in ("to", "cc", "bcc"):
        values = meta.get(field)
        _checked_addresses(f"{where}: {field}", values if isinstance(values, list) else [values])
    where = str(_eml_path(drafts, draft_id, edit))
    for name in ("From", "To", "Cc", "Reply-To"):
        _checked_addresses(f"{where}: {name}", [str(v) for v in message.get_all(name, [])])


def _shown(value):
    """A sidecar destination as a list of text, whatever a hand edit left there."""
    if value is None:
        return []
    return [str(v) for v in value] if isinstance(value, list) else [str(value)]


def draft(drafts, draft_id, edit=None):
    """One edit of a draft as data, the newest when `edit` is None: its sidecar, its header block as
    stored, its text, and `problem`: why it will not send (a newer edit, a send already started, an
    address that fails the check), or None. A bad draft is still read, so it can be listed, shown
    and edited; apply refuses it."""
    edit, meta, raw = _load(drafts, draft_id, edit)
    message = BytesParser(policy=POLICY).parsebytes(raw)
    sending = (drafts / draft_id / SENDING).exists()
    try:
        _check_draft(drafts, draft_id, edit, meta, message)
        problem = f"it is {MAYBE_SENT}" if sending else None
    except Refusal as exc:
        problem = str(exc)
    head = raw.split(b"\r\n\r\n", 1)[0].decode("utf-8", errors="replace")
    body = message.get_body(("plain",))
    return {
        "id": draft_id,
        "edit": edit,
        "ref": f"{draft_id}/{edit}",
        "state": "sending" if sending else "draft",
        "from": str(meta.get("from")),
        "profile": meta["profile"],
        "region": meta["region"],
        "to": _shown(meta.get("to")),
        "cc": _shown(meta.get("cc")),
        "bcc": _shown(meta.get("bcc")),
        "problem": problem,
        "subject": str(message["Subject"] or ""),
        "attachments": [str(p.get_filename()) for p in message.iter_attachments()],
        "path": str(_eml_path(drafts, draft_id, edit)),
        "head": head.replace("\r\n", "\n"),
        "text": str(body.get_content()).replace("\r\n", "\n") if body is not None else "",
    }


def _read_file(path, flag):
    try:
        return path.read_bytes()
    except OSError as exc:
        raise Refusal(f"{flag} {path}: {exc.strerror or exc}") from exc


def _header(message, name, value):
    """Set header `name`; a refusal when the email policy rejects the value (a CR or LF in it)."""
    try:
        message[name] = value
    except ValueError as exc:
        raise Refusal(f"{name} {value!r}: {exc}") from exc


def build(*, senders, drafts, sent=None, store=None,  # pylint: disable=too-many-arguments,too-many-locals
          sender, to, cc, bcc, reply_to, subject, body, attach, in_reply_to, draft_id=None):
    """Build the message, write it as a new draft, or as the next edit of `draft_id`, and return
    it. `sent` and `store` are read only to thread a reply (`in_reply_to`)."""
    if draft_id is not None and draft(drafts, draft_id)["state"] == "sending":
        raise Refusal(f"draft {draft_id} is {MAYBE_SENT}")
    if not sender or not to or not subject or body is None:
        raise Refusal("a draft needs --from, --to, --subject and --body")
    if len(_checked_addresses("--from", [sender])) != 1:
        raise Refusal(f"--from {sender!r}: holds more than one address")
    to_addrs, cc_addrs = _checked_addresses("--to", to), _checked_addresses("--cc", cc)
    bcc_given = _checked_addresses("--bcc", bcc)
    _checked_addresses("--reply-to", reply_to)
    if in_reply_to and _line_break(in_reply_to):
        raise Refusal(f"--in-reply-to {in_reply_to!r}: holds a line break")
    config = sender_settings(sender, senders)
    try:
        text = _read_file(body, "--body").decode("utf-8")
    except UnicodeDecodeError as exc:
        raise Refusal(f"--body {body} is not UTF-8 text") from exc
    message = EmailMessage(policy=POLICY)
    shown, _ = email.utils.parseaddr(sender)
    named = sender if shown or not config.name else email.utils.formataddr((config.name, config.address))
    message["From"] = named  # --from and the config name are checked above, as Reply-To is
    message["To"] = ", ".join(to)  # checked above, as Cc is
    if cc:
        message["Cc"] = ", ".join(cc)
    replies = reply_to or ([config.reply_to] if config.reply_to else [])
    if replies:
        message["Reply-To"] = ", ".join(replies)
    if config.list_unsubscribe:
        message["List-Unsubscribe"] = f"<{_unsubscribe_uri(config.list_unsubscribe)}>"
    _header(message, "Subject", subject)
    message["Date"] = email.utils.formatdate(localtime=True)
    if in_reply_to:
        message["In-Reply-To"], message["References"] = _thread(in_reply_to, sent, store)
    message.set_content(text)
    for path in attach:
        data = _read_file(path, "--attach")
        name = "".join(path.name.splitlines())  # a line break cannot go in a header parameter
        kind = mimetypes.guess_type(name)[0] or "application/octet-stream"
        maintype, subtype = kind.split("/", 1)
        message.add_attachment(data, maintype=maintype, subtype=subtype, filename=name)

    seen = {a.lower() for a in to_addrs + cc_addrs}
    bcc_addrs = []
    for addr in _addresses([config.bcc] if config.bcc else []) + bcc_given:
        if addr.lower() not in seen:
            bcc_addrs.append(addr)
            seen.add(addr.lower())

    return _add_edit(drafts, draft_id, message.as_bytes(), {
        "from": config.address, "profile": config.profile, "region": config.region,
        "to": to_addrs, "cc": cc_addrs, "bcc": bcc_addrs})


def _add_edit(drafts, draft_id, raw, meta):
    """Write the next edit of `draft_id`, or edit 1 of a new draft when it is None. An edit is never
    written over another, and a draft that is gone is not made again."""
    if draft_id is None:
        draft_id = str(uuid.uuid7())
        _make_private_dir(drafts / draft_id)
    taken = [int(p.stem) for p in (drafts / draft_id).glob("*.eml") if EDIT.fullmatch(p.stem)]
    edit = max(taken, default=0) + 1
    try:
        fd = os.open(_eml_path(drafts, draft_id, edit), os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
        with os.fdopen(fd, "wb") as fh:
            fh.write(raw)
        _write_private(_meta_path(drafts, draft_id, edit), (json.dumps(meta, indent=2) + "\n").encode())
    except FileExistsError as exc:
        raise Refusal(f"draft {draft_id} was edited at the same moment; show it, then edit it again") from exc
    except FileNotFoundError as exc:
        raise Refusal(f"draft {draft_id} was sent or deleted just now") from exc
    return draft(drafts, draft_id, edit)


def ses_request(meta, raw):
    """The `sesv2 send-email` input: the raw bytes, and every destination. No FromEmailAddress:
    with it SES rewrites the From header without its display name; without it SES takes the
    sender from the draft's own From header. SES sets the Date to the time of sending either way."""
    destination = {key: meta[field] for key, field in
                   (("ToAddresses", "to"), ("CcAddresses", "cc"), ("BccAddresses", "bcc")) if meta[field]}
    return {
        "Destination": destination,
        "Content": {"Raw": {"Data": base64.b64encode(raw).decode("ascii")}},
    }


def _call_ses(drafts, draft_id, meta, raw):
    """Hand a draft to SES; its MessageId, or a refusal saying what happened."""
    request = drafts / draft_id / ".ses.json"
    command = ["aws", "sesv2", "send-email", "--profile", meta["profile"], "--region", meta["region"],
               "--cli-input-json", f"file://{request}", "--output", "json"]
    try:
        _write_private(request, json.dumps(ses_request(meta, raw)).encode())
        done = subprocess.run(command, capture_output=True, text=True, check=False)
    except OSError as exc:
        _release(drafts, draft_id)
        raise Refusal(f"could not run aws: {exc}; draft {draft_id} not sent") from exc
    finally:
        request.unlink(missing_ok=True)
    if done.returncode != 0:
        _release(drafts, draft_id)
        raise Refusal(f"SES refused draft {draft_id} (aws exit {done.returncode}): {done.stderr.strip()}")
    try:
        return str(json.loads(done.stdout)["MessageId"])
    except (ValueError, KeyError, TypeError) as exc:
        # aws exited 0, so SES may have accepted it: the draft stays `sending`, which refuses
        # a second --apply, rather than risk sending it twice.
        raise Refusal(f"aws exited 0 but printed no MessageId; draft {draft_id} stays 'sending' so it "
                      f"cannot go twice. aws printed: {done.stdout.strip()!r}") from exc


def _sent_line(ref, meta, raw, message_id, when):
    """The sent log's line for one sent edit."""
    message = BytesParser(policy=POLICY).parsebytes(raw)
    return {
        "ses_id": message_id.strip("<>").partition("@")[0],
        "message_id": message_id,
        "draft": ref,
        "sent_at": when.astimezone().isoformat(timespec="seconds"),
        "from": meta["from"],
        "to": meta["to"],
        "cc": meta["cc"],
        "bcc": meta["bcc"],
        "reply_to": _addresses([str(message["Reply-To"])]) if message["Reply-To"] else [],
        "subject": str(message["Subject"] or ""),
        "in_reply_to": str(message["In-Reply-To"]) if message["In-Reply-To"] else None,
        "references": str(message["References"]) if message["References"] else None,
        "attachments": [str(p.get_filename()) for p in message.iter_attachments()],
        "profile": meta["profile"],
        "region": meta["region"],
    }


def _log(sent, line):
    _append_private(sent, json.dumps(line, ensure_ascii=False) + "\n")


def apply(drafts, draft_id, edit, sent):
    """Send one edit, the draft's newest: mark the draft, call SES, append its line to the sent log,
    remove the draft. The edit is read and checked after the mark, so no other run is sending it."""
    _claim(drafts, draft_id, edit)
    try:
        _, meta, raw = _load(drafts, draft_id, edit)
        _check_draft(drafts, draft_id, edit, meta, BytesParser(policy=POLICY).parsebytes(raw))
    except Refusal as exc:
        _release(drafts, draft_id)
        raise Refusal(f"will not send draft {draft_id}/{edit}: {exc}") from exc
    ses_id = _call_ses(drafts, draft_id, meta, raw)
    line = _sent_line(f"{draft_id}/{edit}", meta, raw, f"<{ses_id}@{SES_MESSAGE_DOMAIN}>", datetime.now())
    _log(sent, line)
    _remove(drafts, draft_id)
    return line


def delete(drafts, draft_id, write):
    """Remove a draft with every edit when `write`; return its newest edit, as `draft` shows it."""
    shown = draft(drafts, draft_id)
    if shown["state"] == "sending":
        raise Refusal(f"draft {draft_id} is {MAYBE_SENT}")
    if write:
        _claim(drafts, draft_id, shown["edit"])  # so that no run starts sending it meanwhile
        _remove(drafts, draft_id)
    return shown


def settle(drafts, draft_id, message_id, sent, write):
    """Clear a draft left `sending`. With the Message-ID of its Bcc copy it went: record it in the
    sent log and remove the draft. With None it did not go: it is a draft again. Return (the edit
    that was being sent, its sent line or None); nothing is written unless `write`."""
    mark = drafts / draft_id / SENDING
    if draft(drafts, draft_id)["state"] != "sending":
        raise Refusal(f"draft {draft_id} is not marked 'sending'; there is nothing to settle")
    marked = mark.read_text(encoding="utf-8")
    edit, meta, raw = _load(drafts, draft_id, int(marked) if EDIT.fullmatch(marked) else None)
    ref = f"{draft_id}/{edit}"
    logged = next((line for line in sent_lines(sent) if line.get("draft") == ref), None)
    if message_id is None:
        if logged:
            raise Refusal(f"draft {ref} was sent: the sent log has it as {logged['message_id']}. "
                          f"Settle it with --message-id '{logged['message_id']}'")
        if write:
            _release(drafts, draft_id)
        return draft(drafts, draft_id, edit), None
    if not re.fullmatch(r"<?[^\s<>@]+@[^\s<>@]+>?", message_id):
        raise Refusal(f"--message-id {message_id!r}: not a Message-ID")
    shown = draft(drafts, draft_id, edit)
    line = logged or _sent_line(ref, meta, raw, _bracketed(message_id), datetime.fromtimestamp(mark.stat().st_mtime))
    if write:
        if not logged:
            _log(sent, line)
        _remove(drafts, draft_id)
    return shown, line
