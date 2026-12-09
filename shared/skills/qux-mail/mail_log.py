"""The qux-mail log: every exception mail.py catches or dies of, and every refusal, one line each.

The line is wicket's (wicket's README, "Logs"; wicket.env.LogfmtFormatter): the syslog file
header, then logfmt fields.

    2026-12-09T14:02:11+05:30 vulcan qux-mail[5120]: level=warning event=resolve.file
    outcome=unreadable file=/x/a.eml from=a@example.org to=b@example.net error=RecursionError
    at=mail_store.py:150

(one line). The header is the time to the second with its offset, the host up to its first
dot, and qux-mail[pid]. Then level=, event=<verb>.<step>, and the fields in the order given; a
field with no value is left out, and a value with a space, `=`, `"` or a character that is not
printable is quoted and escaped, so a value never breaks the line. The events:

    <verb>.<step>   outcome=unreadable file from to error at (warning)   an item skipped; the run goes on
    <verb>.<step>   outcome=fallback file from to error at (info)        a value read another way
    qux-mail.end    outcome=refused exit error (error)                    a refusal: error is its message
    qux-mail.end    outcome=crashed file from to error at (critical)      an exception nothing caught

No line holds mail content: no subject, body, header or date value, and no exception's message,
which can quote one. A message is named by its file and the bare addresses in its From and To
headers, read from the raw bytes by `_addresses` and never by the email parser that failed;
error is the exception's type, and at is the line in qux-mail's own files it passed last. The
file is the one being read: given to `caught`, else the one `reading` holds, so a fallback deep
in mail_eml names its message too.

The file is --log or ENINE_MAIL_LOG (mail_paths), which gantry's env.json sets to
~/.local/state/qux-mail/log/qux-mail.log, beside wicket's; its directory is made 0700 and the
file 0600, appended to and never rotated. Lines are written only while mail.py runs a verb
(`start`): delphi loads mail_eml, and its processes write nothing here. With no log set, or one
that cannot be written, the first line that would go there is a warning on stderr instead; the
run goes on.
"""

from __future__ import annotations

import os
import re
import socket
import sys
import traceback
from contextlib import contextmanager
from datetime import datetime
from pathlib import Path
from types import TracebackType

PROGRAM = "qux-mail"
_HERE = os.path.dirname(os.path.realpath(__file__))  # a str: no module holds a Path (test_mail)
_RUN: dict[str, object] = {"verb": None, "path": None, "warned": False, "file": None}


def start(verb: str, path: Path | None) -> None:
    """Log to `path` from here on, each event named for `verb`; None logs nothing."""
    _RUN.update(verb=verb, path=path, warned=False)


def stop() -> None:
    _RUN.update(verb=None, path=None, file=None)


def where_logged() -> str:
    """The log this run writes, for a message that points at it."""
    return f"logged in {_RUN['path']}" if _RUN["path"] else "not logged: ENINE_MAIL_LOG is unset"


def _needs_quotes(c: str) -> bool:
    return c in ' ="' or not c.isprintable()


def _escaped(c: str) -> str:
    """`c` inside a quoted value: \\" \\\\ \\n \\t, \\uXXXX for any other character that is not
    printable (a UTF-16 surrogate pair above U+FFFF), else itself."""
    if c in '"\\':
        return "\\" + c
    if c == "\n":
        return "\\n"
    if c == "\t":
        return "\\t"
    if c.isprintable():
        return c
    code = ord(c)
    if code <= 0xFFFF:
        return f"\\u{code:04x}"
    code -= 0x10000
    return f"\\u{0xD800 + (code >> 10):04x}\\u{0xDC00 + (code & 0x3FF):04x}"


def _value(value: object) -> str:
    text = "true" if value is True else str(value)
    if not any(_needs_quotes(c) for c in text):
        return text
    return '"' + "".join(_escaped(c) for c in text) + '"'


def _present(value: object) -> bool:
    if value is None or value is False:
        return False
    if isinstance(value, (str, list, tuple, dict, set, frozenset)):
        return bool(value)
    return True


def line(level: str, event: str, fields: dict, *, created: float | None = None,
         pid: int | None = None, host: str | None = None) -> str:
    """One log line: `TIME HOST qux-mail[PID]: level= event= ...`; the one home of its shape."""
    when = datetime.fromtimestamp(created if created is not None else datetime.now().timestamp()).astimezone()
    host = (host if host is not None else socket.gethostname()).split(".", 1)[0]
    pairs = [("level", level), ("event", event), *fields.items()]
    body = " ".join(f"{k}={_value(v)}" for k, v in pairs if _present(v))
    return f"{when.isoformat(timespec='seconds')} {host} {PROGRAM}[{pid if pid is not None else os.getpid()}]: {body}"


def write(level: str, event: str, **fields: object) -> None:
    """Append one line while a verb runs; a failed write warns once on stderr and goes on."""
    if _RUN["verb"] is None:
        return
    path = _RUN["path"]
    if path is None:
        if not _RUN["warned"]:
            _RUN["warned"] = True
            print("warning: nothing logged: pass --log FILE or set ENINE_MAIL_LOG", file=sys.stderr)
        return
    try:
        path.parent.mkdir(mode=0o700, parents=True, exist_ok=True)
        fd = os.open(path, os.O_WRONLY | os.O_CREAT | os.O_APPEND, 0o600)
        try:
            os.write(fd, (line(level, event, fields) + "\n").encode("utf-8"))
        finally:
            os.close(fd)
    except OSError as exc:
        if not _RUN["warned"]:
            _RUN["warned"] = True
            print(f"warning: could not write the log {path}: {exc}", file=sys.stderr)


def where(tb: TracebackType | None) -> str | None:
    """`<file>.py:<line>` of the innermost frame in qux-mail's own files, or None."""
    found = None
    for frame, lineno in traceback.walk_tb(tb):
        path = os.path.realpath(frame.f_code.co_filename)
        if os.path.dirname(path) == _HERE:
            found = f"{os.path.basename(path)}:{lineno}"
    return found


def error_text(exc: BaseException) -> str:
    """The exception for the screen: its type and message. The log takes only the type."""
    return f"{type(exc).__name__}: {exc}"


_FILE_ATTR = "qux_mail_file"


@contextmanager
def reading(path):
    """Name `path` as the message being read, for any line logged until the block ends.

    An exception that leaves the block carries the path, so a crash it becomes names it too."""
    before = _RUN["file"]
    _RUN["file"] = path
    try:
        yield
    except BaseException as exc:
        if getattr(exc, _FILE_ATTR, None) is None:
            try:
                setattr(exc, _FILE_ATTR, path)
            except (AttributeError, TypeError):
                pass
        raise
    finally:
        _RUN["file"] = before


_HEAD_BYTES = 65536
_FOLD = re.compile(rb"\r?\n[ \t]+")
_ADDRESS = re.compile(rb"[A-Za-z0-9.!#$%&'*+/=?^_`{|}~-]+@[A-Za-z0-9-]+(?:\.[A-Za-z0-9-]+)*")


def _addresses(path) -> dict[str, str]:
    """{"from": ..., "to": ...}: the bare addresses in the first From and To headers, comma
    joined, read from the raw bytes; {} for a file that cannot be read. No display name."""
    try:
        with open(path, "rb") as fh:
            head = fh.read(_HEAD_BYTES)
    except (OSError, TypeError, ValueError):
        return {}
    head = re.split(rb"\r?\n\r?\n", head, maxsplit=1)[0]
    found: dict[str, str] = {}
    for raw in _FOLD.sub(b" ", head).splitlines():
        name, colon, value = raw.partition(b":")
        field = name.strip().lower().decode("ascii", "replace")
        if colon and field in ("from", "to") and field not in found:
            found[field] = ",".join(dict.fromkeys(a.decode("ascii") for a in _ADDRESS.findall(value)))
    return found


def _message(path) -> dict[str, object]:
    """The fields that name a message: file, from, to; {} for none."""
    return {"file": path, **_addresses(path)} if path is not None else {}


def _being_read(exc: BaseException):
    return getattr(exc, _FILE_ATTR, None) or _RUN["file"]


def caught(step: str, exc: BaseException, *, fallback: bool = False, **what: object) -> dict:
    """Log an exception a loop caught, and return `what` with its error for the screen.

    `what` names the item for the screen (`file=`, `id=`); only `file` reaches the log, with
    the addresses of that message. An item skipped is outcome=unreadable; a value read another
    way, with the item still read, is outcome=fallback."""
    write("info" if fallback else "warning", f"{_RUN['verb'] or PROGRAM}.{step}",
          outcome="fallback" if fallback else "unreadable",
          **_message(what.get("file") or _being_read(exc)),
          error=type(exc).__name__, at=where(exc.__traceback__))
    return {**{k: str(v) for k, v in what.items()}, "error": error_text(exc)}


def refused(code: int, message: str) -> None:
    write("error", f"{PROGRAM}.end", outcome="refused", exit=code, error=message)


def crashed(exc: BaseException) -> None:
    write("critical", f"{PROGRAM}.end", outcome="crashed", **_message(_being_read(exc)),
          error=type(exc).__name__, at=where(exc.__traceback__))
