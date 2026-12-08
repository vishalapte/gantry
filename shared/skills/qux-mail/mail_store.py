"""The mail store: message identity, resolve, and the user-immutable lock that pins a stored message.

Ported from delphi's mail/lib/store.py and the chflags helpers of mail/lib/_pin.py. The store is
wicket's (ADR-MAIL, 2026-11-14), and only wicket files into it (`wicket ingest`):

    <store>/<account>/messages/<YYYY>/<MM>/<stem>.eml

There are no folders. resolve finds a message through wicket's manifest (the row's `stem`), else
by the Message-ID inside each file.

No path lives here: every function that touches the store takes it as `store` (mail_paths.py is
the paths' one home).
"""

import email.utils
import json
import os
import stat
import sys

from mail_eml import LEGACY_ARCHIVE, UNMIGRATED, header_values, read_head, store_dirs


class Refusal(Exception):
    """The run cannot proceed: a bad argument, missing config, a target that does not exist.
    mail.py prints it and exits 2."""


def normalize_message_id(raw):
    """The bare RFC Message-ID (<> stripped, lowercased), or None when absent or empty."""
    if not raw:
        return None
    _, addr = email.utils.parseaddr(raw)
    candidate = (addr or raw).strip().strip("<>").strip().lower()
    return candidate or None


def _refuse_unmigrated(account_dir):
    """Refuse an account still on the archive/ layout, which would read as holding nothing."""
    if (account_dir / LEGACY_ARCHIVE).is_dir():
        raise Refusal(UNMIGRATED.format(account=account_dir.name))


def resolve(message_id, store):
    """The stored .eml for a message-id in `store`, or None; see resolve_many."""
    return resolve_many([message_id], store)[message_id]


def resolve_many(message_ids, store):
    """{message-id: the stored .eml holding it in `store`, or None}.

    Answered in two passes, the second only for the ids the first left open:
      1. wicket's manifests: a row whose id is the id, not excluded, whose `stem` names a file
         under its account's messages/ whose Message-ID header is the id (the row is a cache;
         the file decides). Of several such files, the first in path order.
      2. every file under each account's messages/, by its Message-ID header, in path order,
         from one walk: a file no manifest records.
    The stem cannot be computed from a Message-ID alone (it also hashes Date and From), so no
    pass looks a file up by name. One Message-ID can sit on several files (the same message
    under two accounts); each pass returns the first in sorted path order. Refuses a store
    that is not a directory, as search does, and a store with an account wicket has not migrated.
    """
    found = dict.fromkeys(message_ids)
    if not found:
        return found
    if not store.is_dir():
        raise Refusal(f"no mail root at {store}")
    for account_dir in store_dirs(store):
        _refuse_unmigrated(account_dir)
    normalized = {mid: normalize_message_id(mid) for mid in found}
    answered = _from_manifests({n for n in normalized.values() if n}, manifest_stores(store))
    for mid, key in normalized.items():
        found[mid] = answered.get(key)
    wanted = {}  # normalized id -> the given ids that normalize to it
    for mid, path in found.items():
        if path is None and normalized[mid]:
            wanted.setdefault(normalized[mid], []).append(mid)
    if wanted:
        _match_headers(sorted(store.glob(MESSAGES_GLOB)), wanted, found)
    return found


# wicket's per-account manifest: <store>/<account>/manifest/<YYYY>.jsonl, one JSON row per
# message (wicket ADR 0002). wicket replaces a shard whole through a temp file and a rename,
# so no reader sees it half written; a line that does not parse is skipped all the same.
# A row's `stem` names its file under <store>/<account>/messages/YYYY/MM/ (ADR-MAIL).
MANIFEST_DIRNAME = "manifest"
MESSAGES_GLOB = "[!.]*/messages/[0-9][0-9][0-9][0-9]/[0-9][0-9]/*.eml"


def message_files(account_dir):
    """{stem: file} for every file under one account's messages/; the first in path order wins."""
    found = {}
    for path in sorted(account_dir.glob("messages/[0-9][0-9][0-9][0-9]/[0-9][0-9]/*.eml")):
        found.setdefault(path.stem, path)
    return found


def manifest_rows(store_dir):
    """Every row in one store's manifest shards, oldest shard first; none when it has none."""
    for shard in sorted((store_dir / MANIFEST_DIRNAME).glob("*.jsonl")):
        try:
            text = shard.read_text(encoding="utf-8", errors="replace")
        except OSError:
            continue
        for line in text.splitlines():
            try:
                row = json.loads(line)
            except ValueError:
                continue
            if isinstance(row, dict):
                yield row


def manifest_stores(store):
    """The account directories under `store` that hold a manifest, sorted."""
    if not store.is_dir():
        return []
    return [d for d in store_dirs(store) if (d / MANIFEST_DIRNAME).is_dir()]


def _from_manifests(keys, account_dirs):
    """{normalized id: its stored file} for the ids the manifests answer, each verified.

    A row's id is wicket's key, made by the same normalization as ours; a second copy's id is
    `<key>|<provider>:<native-id>`, so the key is the part before `|`.
    """
    candidates = {}
    for store_dir in account_dirs:
        files = None  # the account's messages/, indexed only if a row asks
        for row in manifest_rows(store_dir):
            key = str(row.get("id", "")).split("|", 1)[0]
            if key in keys and row.get("stem") and not row.get("excluded"):
                files = message_files(store_dir) if files is None else files
                if str(row["stem"]) in files:
                    candidates.setdefault(key, set()).add(files[str(row["stem"])])
    answered = {}
    for key, paths in candidates.items():
        for path in sorted(paths):
            if key in message_ids_in(path):
                answered[key] = path
                break
    return answered


def message_ids_in(path):
    """The normalized Message-IDs in a file's header block; none when it cannot be read."""
    try:
        low = read_head(path).lower()
    except OSError:
        return set()
    return {normalize_message_id(value.decode("utf-8", errors="replace"))
            for value in header_values(low, (b"message-id",))}


def _match_headers(files, wanted, found):
    """Fill `found` for each wanted id from the first file whose Message-ID header is it.

    Each file's header block is read and its Message-ID values taken from the raw bytes, folds
    joined, then normalized as the id was; no header is parsed, and a body or another
    message's References never counts.
    """
    for path in files:
        if not wanted:
            return
        for normalized in message_ids_in(path):
            for mid in wanted.pop(normalized, ()):
                found[mid] = path


# The user-immutable flag is a BSD/macOS file flag: os.chflags and st_flags exist only there.
# Off macOS the three helpers refuse, and mail.py's pin refuses before reaching them.
if sys.platform == "darwin":

    def is_locked(p):
        """Whether the user-immutable flag is set on a file."""
        return bool(os.stat(p).st_flags & stat.UF_IMMUTABLE)

    def lock(p):
        """Set the user-immutable flag on a file (chflags uchg)."""
        os.chflags(p, os.stat(p).st_flags | stat.UF_IMMUTABLE)  # pylint: disable=no-member

    def unlock(p):
        """Clear the user-immutable flag on a file (chflags nouchg)."""
        os.chflags(p, os.stat(p).st_flags & ~stat.UF_IMMUTABLE)  # pylint: disable=no-member

else:

    def _unavailable():
        return OSError("mail pin needs the macOS user-immutable flag (os.chflags)")

    def is_locked(p):
        """Whether the user-immutable flag is set: unavailable off macOS."""
        raise _unavailable()

    def lock(p):
        """Set the user-immutable flag: unavailable off macOS."""
        raise _unavailable()

    def unlock(p):
        """Clear the user-immutable flag: unavailable off macOS."""
        raise _unavailable()
