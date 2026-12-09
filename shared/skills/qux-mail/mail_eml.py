"""Reading archived .eml files: the header, date, body and account helpers.

Ported from delphi's core/eml.py. Stdlib only; reads no path of its own, the caller passes
the mail root. Every exception a helper here catches is logged as a fallback (mail_log),
which writes only while mail.py runs a verb. delphi loads this file by path, with no mail_log
beside it on sys.path, so this module never imports it: it logs through the one mail.py loaded.
"""

import html
import json
import re
import sys
from datetime import timezone
from email.header import decode_header, make_header
from email.utils import parsedate_to_datetime
from pathlib import Path



def _fallback(step, exc, **what):
    """Log an exception a helper caught and read around, when mail.py has loaded mail_log."""
    log = sys.modules.get("mail_log")
    if log is not None:
        log.caught(step, exc, fallback=True, **what)

_HEAD_CHUNK = 16384
_HEAD_CAP = 1 << 20


def read_head(path: Path) -> bytes:
    """The bytes before the first blank line: the header block, never the body."""
    buf = b""
    with open(path, "rb") as fh:
        while len(buf) < _HEAD_CAP:
            chunk = fh.read(_HEAD_CHUNK)
            if not chunk:
                break
            buf += chunk
            ends = [k for k in (buf.find(b"\r\n\r\n"), buf.find(b"\n\n")) if k >= 0]
            if ends:
                return buf[: min(ends)]
    return buf


def _line_end(low, i):
    """(end of the line at `i`, start of the next line); a line ends at CRLF, CR or LF."""
    lf = low.find(b"\n", i)
    cr = low.find(b"\r", i, lf if lf >= 0 else len(low))  # only up to the LF: an LF file has no CR
    k = cr if cr >= 0 else lf
    if k < 0:
        return len(low), len(low)
    return k, k + 2 if low[k : k + 2] == b"\r\n" else k + 1


def header_values(low, names):
    """Each value of a header in `names` found in lowercased raw bytes, folds joined.

    A header is its name at the start of a line, optional spaces, a colon, and its lines while
    the next one starts with a space or tab (a fold); the line ends are dropped. Read from the
    bytes, with no parse, so a whole file can be screened at the speed of bytes.find.
    """
    for name in names:
        i = low.find(name)
        while i >= 0:
            j = i + len(name)
            at_line_start = i == 0 or low[i - 1] in b"\r\n"
            while at_line_start and j < len(low) and low[j] in b" \t":
                j += 1
            if at_line_start and j < len(low) and low[j] == ord(":"):
                parts, k = [], j + 1
                while True:
                    end, nxt = _line_end(low, k)
                    parts.append(low[k:end])
                    if nxt >= len(low) or low[nxt] not in b" \t":
                        break
                    k = nxt
                yield b"".join(parts)
                i = low.find(name, nxt)
            else:
                i = low.find(name, i + 1)


def decode_hdr(raw):
    """Decode an RFC 2047-encoded header value to a plain string; tolerate junk."""
    if not raw:
        return ""
    try:
        return str(make_header(decode_header(raw))).strip()
    except Exception as exc:  # pylint: disable=broad-exception-caught
        # Malformed encoded-words raise a grab-bag of errors; never abort the walk.
        _fallback("header", exc)
        return raw.strip()


def parse_mail_date(value):
    """A mail date header value as an aware datetime in its own offset; a "-0000" zone is UTC.

    parsedate_to_datetime returns "-0000" (RFC 5322: UTC, sender's zone unknown) as a naive
    datetime, which .timestamp() and .astimezone() would read as this machine's local time.
    Raises what parsedate_to_datetime raises on an unreadable value; returns None where it does.
    """
    parsed = parsedate_to_datetime(str(value))
    if parsed is not None and parsed.tzinfo is None:
        parsed = parsed.replace(tzinfo=timezone.utc)
    return parsed


def msg_date(msg):
    """(sortable epoch, YYYY-MM-DD) for a message's Date, or None on failure.

    The epoch is the instant. The day is the sender's calendar day, read in the Date's own
    offset (UTC for "-0000"), not this machine's local day and not the UTC day: a Date of
    23:00 +0900 keeps its own day. search compares the IST day of the epoch instead
    (mail_search.IST).
    """
    raw = ""
    try:
        raw = msg.get("Date", "")
        if not str(raw).strip():
            return None  # no Date: nothing to read, and nothing to log
        dt = parse_mail_date(raw)
        if dt is None:
            return None
        return dt.timestamp(), dt.date().isoformat()
    except Exception as exc:  # pylint: disable=broad-exception-caught
        # parsedate_to_datetime raises varied errors on the many malformed dates.
        _fallback("date", exc)
        return None


def html_to_text(raw):
    """Crudely reduce HTML to text: drop style/script, turn block tags into newlines, strip
    the rest, unescape entities."""
    s = re.sub(r"(?is)<(script|style)\b.*?</\1>", " ", raw)
    s = re.sub(r"(?i)<br\s*/?>", "\n", s)
    s = re.sub(r"(?i)</(?:p|div|tr)>", "\n", s)
    s = re.sub(r"<[^>]+>", " ", s)
    return html.unescape(s)


def _decode_part(part):
    """Decode one MIME part to text using its charset, errors='replace'."""
    try:
        payload = part.get_payload(decode=True)
    except Exception as exc:  # pylint: disable=broad-exception-caught
        _fallback("part", exc)
        payload = None
    if not isinstance(payload, (bytes, bytearray)):
        content = part.get_payload()
        return content if isinstance(content, str) else ""
    charset = part.get_content_charset() or "utf-8"
    try:
        return payload.decode(charset, errors="replace")
    except (LookupError, TypeError) as exc:
        _fallback("charset", exc)
        return payload.decode("utf-8", errors="replace")


def body_text(msg):
    """The message body as text: prefer text/plain, else strip text/html."""
    try:
        part = msg.get_body(preferencelist=("plain", "html"))
    except Exception as exc:  # pylint: disable=broad-exception-caught
        _fallback("body", exc)
        part = None
    if part is None:
        return ""
    text = _decode_part(part)
    if part.get_content_type() == "text/html":
        text = html_to_text(text)
    return text






def _text_parts(part, depth=0):
    """Every text/plain and text/html part under `part`, in order, as a dict each. `depth` counts
    the attached messages (message/rfc822 parts) a part sits inside: 0 is the mail itself."""
    if part.get_content_type() == "message/rfc822" or part.is_multipart():
        inner = depth + 1 if part.get_content_type() == "message/rfc822" else depth
        payload = part.get_payload()
        children = payload if isinstance(payload, list) else []
        return [found for child in children for found in _text_parts(child, inner)]
    ctype = part.get_content_type()
    if ctype not in ("text/plain", "text/html"):
        return []
    try:
        content = part.get_content()
    except Exception as exc:  # pylint: disable=broad-exception-caught
        _fallback("part", exc)
        content = _decode_part(part)  # an unknown charset: decode with replacement instead
    return [{"type": ctype, "content": content, "attachment": part.is_attachment(),
             "filename": part.get_filename(), "depth": depth}]

def get_body(msg, type="text"):  # pylint: disable=redefined-builtin
    """The message's body as a string: plain text (`type` "text"), HTML ("html"), or every
    text part as a JSON list ("json").

    "text" and "html" pick the body as email's own get_body does, which skips attachments, so
    an attached .txt or .html file is never read as the body; "" when there is no body of that
    type. "json" lists every text/plain and text/html part in order, attachments included and
    marked, and the parts of an attached message (message/rfc822) with its depth:
    [{"type", "content", "attachment", "filename", "depth"}], "[]" when there is none. `msg` is
    from email.message_from_bytes(raw, policy=email.policy.default). delphi imports this by
    name: keep the name and signature.
    """
    if type == "json":
        return json.dumps(_text_parts(msg), ensure_ascii=False)
    subtype = {"text": "plain", "html": "html"}.get(type)
    if subtype is None:
        raise ValueError(f'get_body type must be "text", "html" or "json", not {type!r}')
    try:
        part = msg.get_body(preferencelist=(subtype,))
        return part.get_content() if part is not None else ""
    except Exception as exc:  # pylint: disable=broad-exception-caught
        # A malformed part or an unknown charset: no body of that type, never a crash.
        _fallback("body", exc)
        return ""

# A store before wicket's 2026-11-14 migration keeps <account>/archive/; reading it as the new
# layout would find nothing, so every reader refuses it instead (wicket does the same).
LEGACY_ARCHIVE = "archive"
UNMIGRATED = "{account}: the store still uses the archive/ layout; run `wicket migrate` first"


def store_dirs(root: Path):
    """Every directory under the store root that can be an account, sorted. A dot-dir is not one:
    wicket keeps its backups there (.backup-*, .deleted-*, .duplicates*) beside .git, and its own
    account listing skips them the same way."""
    return sorted(d for d in root.iterdir() if d.is_dir() and not d.name.startswith("."))


def account_dirs(root: Path, account):
    """Account dirs to scan under `root`: the named one, or every dir with messages/.

    Raises FileNotFoundError, naming what is missing, when the named account has no messages/
    or the root does not exist, and when an account still has the archive/ layout (wicket's
    `migrate` has not run: it would read as empty); the caller turns it into its own refusal.
    """
    if not root.is_dir():
        raise FileNotFoundError(f"no mail root at {root}")
    for d in [root / account] if account else store_dirs(root):
        if (d / LEGACY_ARCHIVE).is_dir():
            raise FileNotFoundError(UNMIGRATED.format(account=d.name))
    if account:
        d = root / account
        if not (d / "messages").is_dir():
            raise FileNotFoundError(f"no messages/ under {d}")
        return [d]
    return [d for d in store_dirs(root) if (d / "messages").is_dir()]
