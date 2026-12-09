"""Tests for shared/skills/qux-mail: the store, resolve, pin and the command line.
Run: python3 -m unittest test_mail test_mail_search test_mail_send test_mail_dmarc

Lives at the repo root for the reason test_git_boundary.py gives: a top-level file is never
installed. The scripts hold no path: every path they read or write (the mail store,
the sender config, the drafts folder, the sent log) comes from a flag
or an ENINE_MAIL_* variable, and MailCase sets only temp-dir values after removing any the
environment had. Every address, name and message-id here is made up.
"""

import contextlib
import email
import email.policy
import email.utils
import hashlib
import io
import json
import os
import re
import shutil
import subprocess
import sys
import tempfile
import time
import unittest
from datetime import datetime, timezone
from pathlib import Path
from unittest import mock

from test_mail_configure import load

mail = load("qux-mail", "mail.py")
store = sys.modules["mail_store"]
search_module = sys.modules["mail_search"]
send_module = sys.modules["mail_send"]
paths_module = sys.modules["mail_paths"]
MODULES = (mail, store, search_module, send_module, sys.modules["mail_eml"], paths_module, sys.modules["mail_dmarc"],
           sys.modules["mail_log"])
log_module = sys.modules["mail_log"]
DEEP = "(" * 5000 + ")" * 5000  # nested past Python's recursion limit: its address parser raises

OWNER = "owner@example.com"
MSGID = "test-0001@mail.example.com"


@contextlib.contextmanager
def local_zone(name):
    """Run the block with this process's local time zone set to `name`, then restore it, so a
    test of how a date is read does not depend on the zone of the machine running it."""
    before = os.environ.get("TZ")
    os.environ["TZ"] = name
    time.tzset()
    try:
        yield
    finally:
        if before is None:
            os.environ.pop("TZ", None)
        else:
            os.environ["TZ"] = before
        time.tzset()


class MailCase(unittest.TestCase):
    """A temp dir holding every path the scripts touch.

    The five paths are given the way a consumer gives them, by ENINE_MAIL_* variables, and
    any such variable already in the environment is removed first, so no test reads a real path.
    """

    def setUp(self):
        self.tmp = Path(tempfile.mkdtemp())
        self.addCleanup(self._remove)
        self.root = self.tmp / "mail"
        self.senders = self.tmp / "senders.toml"
        self.drafts = self.tmp / "out" / "drafts"
        self.sent = self.tmp / "out" / "sent.jsonl"
        self.log = self.tmp / "state" / "log" / "qux-mail.log"
        environ = {key: value for key, value in os.environ.items() if not key.startswith("ENINE_MAIL_")}
        environ.update(ENINE_MAIL_STORE=str(self.root), ENINE_MAIL_SENDERS=str(self.senders), ENINE_MAIL_DRAFTS=str(self.drafts),
                       ENINE_MAIL_SENT=str(self.sent), ENINE_MAIL_LOG=str(self.log))
        patcher = mock.patch.dict(os.environ, environ, clear=True)
        patcher.start()
        self.addCleanup(patcher.stop)

    def filed(self):
        """eml(OWNER, "bob@example.org") in the store where wicket would file it; its path."""
        path = self.root / OUTBOUND_RELPATH
        path.parent.mkdir(parents=True)
        path.write_bytes(eml(OWNER, "bob@example.org"))
        return path

    def logged(self, event=None):
        """The log's lines, those naming `event=` when given."""
        lines = self.log.read_text().splitlines() if self.log.exists() else []
        return [line for line in lines if event is None or f" event={event} " in line]

    def resolve(self, message_id):
        return store.resolve(message_id, self.root)

    def resolve_many(self, message_ids):
        return store.resolve_many(message_ids, self.root)

    def search(self, **kwargs):
        return search_module.search(store=self.root, **kwargs)

    def _remove(self):
        """pin sets the user-immutable flag; clear it so the temp dir can be removed."""
        if sys.platform == "darwin":
            for path in self.tmp.rglob("*"):
                with contextlib.suppress(OSError):
                    os.chflags(path, 0)  # pylint: disable=no-member
        shutil.rmtree(self.tmp, ignore_errors=True)

    def run_cli(self, *argv):
        """(exit code, stdout, stderr) of mail.py with these arguments."""
        out, err = io.StringIO(), io.StringIO()
        with contextlib.redirect_stdout(out), contextlib.redirect_stderr(err):
            code = mail.main(list(argv))
        return code, out.getvalue(), err.getvalue()


def eml(from_addr, to_addr, *, msgid=MSGID, date="Wed, 08 Jul 2026 09:56:11 -0400"):
    return (f"From: {from_addr}\r\nTo: {to_addr}\r\nDate: {date}\r\n"
            f"Message-ID: <{msgid}>\r\nSubject: hi\r\n\r\nbody\r\n").encode()


def parsed(raw):
    return email.message_from_bytes(raw, policy=email.policy.default)


def stem(raw):
    """A file name for a stored message. wicket makes the real one; nothing here computes it."""
    return hashlib.sha1(raw).hexdigest()[:16]


OUTBOUND_RELPATH = f"{OWNER}/messages/2026/07/{stem(eml(OWNER, 'bob@example.org'))}.eml"


def store_walks(glob):
    """How many store-wide walks (resolve's Message-ID scan) a patched Path.glob recorded."""
    return sum(1 for call in glob.call_args_list if call.args[1] == store.MESSAGES_GLOB)


def counting_glob():
    """Path.glob, patched to record each call and still glob."""
    return mock.patch.object(Path, "glob", autospec=True, side_effect=Path.glob)


class Isolation(MailCase):
    def test_no_module_holds_a_path_of_its_own(self):
        for module in MODULES:
            for name, value in vars(module).items():
                self.assertNotIsInstance(value, Path, f"{module.__name__}.{name} = {value}")
            source = Path(module.__file__).read_text(encoding="utf-8")
            self.assertNotIn("Path.home", source, module.__name__)
            self.assertNotIn("expanduser(\"~", source, module.__name__)


VARIABLES = {"store": "ENINE_MAIL_STORE", "senders": "ENINE_MAIL_SENDERS",
             "drafts": "ENINE_MAIL_DRAFTS", "sent": "ENINE_MAIL_SENT", "log": "ENINE_MAIL_LOG"}
FLAGS = {"store": "--store", "senders": "--senders", "drafts": "--drafts", "sent": "--sent", "log": "--log"}
SENDER_CONFIG = '[defaults]\nregion = "us-east-1"\n[domains."example.org"]\nprofile = "p"\n'


class PathsFromTheConsumer(MailCase):
    """No path has a default: each comes from its flag or its variable, and a verb needs only its own."""

    def setUp(self):
        super().setUp()
        self.root.mkdir()
        self.senders.write_text(SENDER_CONFIG)
        self.body = self.tmp / "body.txt"
        self.body.write_text("hello\n")
        self.message = ["--from", "desk@example.org", "--to", "bob@example.net", "--subject", "S",
                        "--body", str(self.body)]

    def only(self, *names):
        """The environment with only these paths' variables set."""
        environ = {k: v for k, v in os.environ.items() if not k.startswith("ENINE_MAIL_")}
        environ.update({VARIABLES[n]: os.environ[VARIABLES[n]] for n in names})
        return mock.patch.dict(os.environ, environ, clear=True)

    def test_a_missing_path_refuses_and_names_its_flag_and_variable(self):
        with self.only():
            code, out, err = self.run_cli("search", "--subject", "x")
        self.assertEqual((code, out), (2, ""))
        self.assertIn("search needs the mail store: pass --store DIR or set ENINE_MAIL_STORE", err)
        with self.only():
            code, _, err = self.run_cli("draft")
        self.assertIn("--drafts DIR or set ENINE_MAIL_DRAFTS", err)
        self.assertIn("--sent FILE or set ENINE_MAIL_SENT", err)

    def test_each_path_from_its_flag_before_or_after_the_verb(self):
        with self.only():
            self.assertEqual(self.run_cli("search", "--subject", "x", "--store", str(self.root))[0], 1)
            self.assertEqual(self.run_cli("--store", str(self.root), "search", "--subject", "x")[0], 1)
            argv = ["draft", *self.message, "--senders", str(self.senders), "--drafts", str(self.drafts)]
            self.assertEqual(self.run_cli(*argv)[0], 0)
            self.assertEqual(self.run_cli("--drafts", str(self.drafts), "--sent", str(self.sent), "draft")[0], 0)

    def test_a_flag_beats_its_variable(self):
        wrong = self.tmp / "wrong-store"
        with mock.patch.dict(os.environ, {"ENINE_MAIL_STORE": str(wrong)}):
            self.assertEqual(self.run_cli("search", "--subject", "x")[0], 2)  # no store at the variable's path
            self.assertEqual(self.run_cli("search", "--subject", "x", "--store", str(self.root))[0], 1)
        self.assertEqual(mail.mail_paths.resolve(mail.parser().parse_args(["--drafts", "/a", "draft"]),
                                                 {"ENINE_MAIL_DRAFTS": "/b", "ENINE_MAIL_SENT": ""}).drafts, Path("/a"))
        self.assertIsNone(mail.mail_paths.resolve(mail.parser().parse_args(["draft"]), {"ENINE_MAIL_SENT": ""}).sent)

    def test_a_verb_takes_only_the_path_flags_it_uses(self):
        with contextlib.redirect_stderr(io.StringIO()), self.assertRaises(SystemExit):
            mail.parser().parse_args(["search", "--subject", "x", "--senders", "f"])

    def test_each_verb_needs_only_its_own_paths(self):
        self.run_cli("draft", *self.message)  # a draft, with every path set
        (draft_id,) = send_module.ids(self.drafts)
        cases = [
            (("search", "--subject", "x"), ("store",)),
            (("resolve", MSGID), ("store",)),
            (("draft",), ("drafts", "sent")),
            (("draft", draft_id), ("drafts",)),
            (("send", draft_id), ("drafts",)),
            (("delete", draft_id), ("drafts",)),
            (("draft", *self.message), ("senders", "drafts")),
            (("send", *self.message), ("senders", "drafts")),
            (("draft", *self.message, "--in-reply-to", "p@example.net"), ("senders", "drafts", "sent", "store")),
        ]
        if hasattr(os, "chflags"):
            cases.append((("pin", MSGID, "--check"), ("store",)))
        for argv, needed in cases:
            with self.only(*needed):
                code, _, err = self.run_cli(*argv)
            self.assertNotEqual(code, 2, (argv, err))
            for missing in needed:
                with self.only(*(n for n in needed if n != missing)):
                    code, _, err = self.run_cli(*argv)
                self.assertEqual(code, 2, (argv, missing))
                self.assertIn(f"{FLAGS[missing]} ", err)
                self.assertIn(VARIABLES[missing], err)

    def test_send_apply_needs_the_drafts_and_the_sent_log(self):
        self.run_cli("draft", *self.message)
        (draft_id,) = send_module.ids(self.drafts)
        for argv in (("send", f"{draft_id}/1", "--apply"), ("settle", draft_id, "--not-sent")):
            with self.only("drafts"):
                code, _, err = self.run_cli(*argv)
            self.assertEqual(code, 2)
            self.assertIn("--sent FILE or set ENINE_MAIL_SENT", err)


class Store(MailCase):
    def test_normalize_message_id_strips_and_lowercases(self):
        self.assertEqual(store.normalize_message_id("<ABC@Host.Example>"), "abc@host.example")
        self.assertIsNone(store.normalize_message_id("  "))
        self.assertIsNone(store.normalize_message_id(None))


class LayoutGuards(MailCase):
    """An unmigrated store is refused, and a dot directory is no account."""

    def test_an_account_still_on_archive_is_refused_by_resolve_and_search(self):
        (self.root / OWNER / "archive").mkdir(parents=True)
        with self.assertRaisesRegex(store.Refusal, "run `wicket migrate` first"):
            store.resolve(MSGID, self.root)
        code, _, err = self.run_cli("search", "--subject", "x")
        self.assertEqual(code, 2)
        self.assertIn("run `wicket migrate` first", err)

    def test_a_dot_dir_is_not_an_account(self):
        """wicket's backups sit beside the accounts: one still on archive/ refuses nothing, and
        one holding messages/ and a manifest is never searched or resolved into."""
        (self.root / ".backup-old" / "archive").mkdir(parents=True)
        backup = self.root / ".backup-new"
        held = backup / "messages" / "2026" / "07" / "18f2aa00bb11cc22.eml"
        held.parent.mkdir(parents=True)
        held.write_bytes(eml(OWNER, "bob@example.org"))
        (backup / "manifest").mkdir()
        (backup / "manifest" / "2026.jsonl").write_text(
            json.dumps({"id": MSGID, "stem": held.stem, "downloaded": True}) + "\n")
        self.assertIsNone(store.resolve(MSGID, self.root))
        self.assertEqual(store.manifest_stores(self.root), [])
        own = self.root / OUTBOUND_RELPATH
        own.parent.mkdir(parents=True)
        own.write_bytes(eml(OWNER, "bob@example.org"))
        self.assertEqual(store.resolve(MSGID, self.root), own)
        code, out, err = self.run_cli("search", "--subject", "hi")
        self.assertEqual(code, 0, err)
        self.assertIn(str(own), out)
        self.assertNotIn(".backup", out)


class OnlyWicketFiles(MailCase):
    """mail.py has no verb that files: the store's accounts and names are wicket's."""

    def test_there_is_no_ingest(self):
        with contextlib.redirect_stderr(io.StringIO()), self.assertRaises(SystemExit):
            mail.main(["ingest", "m.eml", "--apply"])
        self.assertFalse(self.root.exists())
        self.assertIn("wicket ingest --src FILE", self.run_cli()[1])


class Resolve(MailCase):
    def test_resolve_finds_by_message_id(self):
        filed = self.filed()
        hit = self.resolve(MSGID)
        self.assertEqual(hit, filed)
        self.assertIsNone(self.resolve("no-such-id@nowhere.example"))
        code, out, _ = self.run_cli("resolve", f"<{MSGID}>")
        self.assertEqual((code, out.strip()), (0, str(hit)))
        code, out, err = self.run_cli("resolve", "no-such-id@nowhere.example")
        self.assertEqual((code, out), (1, ""))
        self.assertIn("not found", err)


class MissingStore(MailCase):
    """A store path that names nothing is refused (exit 2) by resolve and pin, as search refuses
    it, rather than read as a store that holds none of the ids."""

    def assertRefused(self, *argv):
        code, out, err = self.run_cli(*argv)
        self.assertEqual((code, out), (2, ""), argv)
        self.assertEqual(err, f"refused: no mail root at {self.root}\n", argv)

    def test_resolve_refuses_a_missing_store(self):
        self.assertFalse(self.root.exists())
        self.assertRefused("resolve", MSGID)
        with self.assertRaises(store.Refusal):
            self.resolve_many([MSGID])

    @unittest.skipUnless(hasattr(os, "chflags"), "mail pin needs macOS chflags")
    def test_pin_refuses_a_missing_store_in_every_mode(self):
        for argv in (("pin", MSGID, "--check"), ("pin", MSGID), ("pin", MSGID, "--apply"),
                     ("pin", "--unpin", MSGID)):
            self.assertRefused(*argv)
        self.assertFalse(self.root.exists())

    def test_search_refuses_it_the_same_way(self):
        self.assertRefused("search", "--subject", "x")


class ResolveByHeader(MailCase):
    """The harvest names files another way: resolve finds a message by the Message-ID inside it."""

    def harvested(self, stem, msgid_header, *, account=OWNER, extra=b"", body=b"body"):
        folder = self.tmp / "mail" / account / "messages" / "2026" / "08"
        folder.mkdir(parents=True, exist_ok=True)
        path = folder / f"{stem}.eml"
        path.write_bytes(b"From: alice@example.org\r\nTo: owner@example.com\r\n" + extra
                         + b"Message-ID:" + msgid_header + b"\r\nSubject: hi\r\n\r\n" + body + b"\r\n")
        return path

    def test_a_harvested_file_with_an_unrelated_name_resolves(self):
        path = self.harvested("18c2f0a1b2c3d4e5", b" <harvest-0001@mail.example.org>")
        self.assertEqual(self.resolve("<harvest-0001@mail.example.org>"), path)
        code, out, _ = self.run_cli("resolve", "harvest-0001@mail.example.org")
        self.assertEqual((code, out.strip()), (0, str(path)))

    def test_case_folding_and_a_comment_still_match(self):
        path = self.harvested("aaaa000000000001", b"\r\n <Harvest-0002@Mail.Example.ORG> (sent by the list)")
        self.assertEqual(self.resolve("harvest-0002@mail.example.org"), path)
        commented = self.harvested("aaaa000000000002", b" <part(x)one-0003@mail.example.org>")
        self.assertEqual(self.resolve("<partone-0003@mail.example.org>"), commented)

    def test_an_id_only_in_a_body_or_references_does_not_resolve(self):
        self.harvested("bbbb000000000001", b" <other-0001@mail.example.org>",
                       extra=b"References: <wanted-0009@mail.example.org>\r\n",
                       body=b"see <wanted-0009@mail.example.org>")
        self.assertIsNone(self.resolve("wanted-0009@mail.example.org"))
        self.assertEqual(self.run_cli("resolve", "wanted-0009@mail.example.org")[0], 1)

    def test_several_ids_are_answered_in_one_walk(self):
        first = self.harvested("cccc000000000001", b" <many-0001@mail.example.org>")
        second = self.harvested("cccc000000000002", b" <many-0002@mail.example.org>")
        self.harvested("cccc000000000003", b" <unrelated-0003@mail.example.org>")
        reads = []
        real_read = store.read_head

        def read(path):
            reads.append(path.name)
            return real_read(path)

        with mock.patch.object(store, "read_head", read), counting_glob() as glob:
            found = self.resolve_many(["many-0001@mail.example.org", "<many-0002@mail.example.org>",
                                        "missing-0004@mail.example.org"])
        self.assertEqual(found, {"many-0001@mail.example.org": first, "<many-0002@mail.example.org>": second,
                                 "missing-0004@mail.example.org": None})
        self.assertEqual(store_walks(glob), 1)
        self.assertEqual(sorted(reads), sorted(set(reads)))  # each file's header read at most once

    def test_the_first_in_path_order_wins(self):
        msgid = b" <" + MSGID.encode() + b">"
        later = self.harvested("ffff000000000001", msgid, account="z@example.com")
        earlier = self.harvested("ffff000000000002", msgid, account="a@example.com")
        self.assertEqual(self.resolve(MSGID), earlier)
        self.assertTrue(later.exists())


def write_manifest(store_dir, rows, *, year=2026, tail=""):
    """A wicket manifest shard as wicket writes it: one sorted-key JSON row per line."""
    shard = store_dir / "manifest" / f"{year}.jsonl"
    shard.parent.mkdir(parents=True, exist_ok=True)
    shard.write_text("".join(json.dumps(row, sort_keys=True) + "\n" for row in rows) + tail)
    return shard


class ResolveFromManifest(MailCase):
    """wicket's manifest answers resolve before any walk; the file still has the last word."""

    harvested = ResolveByHeader.harvested

    def setUp(self):
        super().setUp()
        self.reads = []
        real_read = store.read_head

        def read(path):
            self.reads.append(path.name)
            return real_read(path)

        for patcher in (mock.patch.object(store, "read_head", read), counting_glob()):
            self.glob = patcher.start()
            self.addCleanup(patcher.stop)

    def row(self, key, stem, **extra):
        return {"id": key, "msgid": "18f2", "thread_id": "1", "downloaded": True, "stem": stem, **extra}

    def walks(self):
        return store_walks(self.glob)

    def test_a_manifest_row_answers_without_a_walk(self):
        target = self.harvested("1111000000000001", b" <man-0001@mail.example.org>")
        for i in range(2, 5):
            self.harvested(f"111100000000000{i}", f" <other-000{i}@mail.example.org>".encode())
        write_manifest(self.tmp / "mail" / OWNER, [self.row("man-0001@mail.example.org", target.stem)],
                       tail='{"id": "torn-0001@mail.exa')  # a torn last line is skipped
        self.assertEqual(self.resolve("<MAN-0001@mail.example.org>"), target)
        self.assertEqual(self.reads, [target.name])  # the one file, to confirm the row
        self.assertEqual(self.walks(), 0)

    def test_a_second_copys_key_and_two_stores_take_the_first_path(self):
        first = self.harvested("2222000000000001", b" <dup-0001@mail.example.org>", account="a@example.com")
        later = self.harvested("2222000000000002", b" <dup-0001@mail.example.org>", account="z@example.com")
        write_manifest(self.tmp / "mail" / "z@example.com", [self.row("dup-0001@mail.example.org", later.stem)])
        write_manifest(self.tmp / "mail" / "a@example.com",
                       [self.row("dup-0001@mail.example.org|gmail:19a0", first.stem)])
        self.assertEqual(self.resolve("dup-0001@mail.example.org"), first)
        self.assertEqual(self.walks(), 0)

    def test_a_row_that_cannot_be_trusted_falls_back_to_the_walk(self):
        real = self.harvested("3333000000000001", b" <fall-0001@mail.example.org>")
        wrong = self.harvested("3333000000000002", b" <someone-else@mail.example.org>")
        write_manifest(self.tmp / "mail" / OWNER, [
            self.row("fall-0001@mail.example.org", "0000000000000000"),  # stale: no such file
            self.row("fall-0001@mail.example.org", wrong.stem),  # the file holds another id
            self.row("fall-0001@mail.example.org", real.stem, excluded="duplicate of x"),
        ])
        self.assertEqual(self.resolve("fall-0001@mail.example.org"), real)
        self.assertEqual(self.walks(), 1)

    def test_several_ids_mix_manifest_and_walk(self):
        from_row = self.harvested("4444000000000001", b" <mix-0001@mail.example.org>")
        walked = self.harvested("4444000000000002", b" <mix-0002@mail.example.org>")
        filed = self.filed()
        write_manifest(self.tmp / "mail" / OWNER, [self.row("mix-0001@mail.example.org", from_row.stem)])
        found = self.resolve_many(["mix-0001@mail.example.org", MSGID, "mix-0002@mail.example.org"])
        self.assertEqual(found, {"mix-0001@mail.example.org": from_row, MSGID: filed,
                                 "mix-0002@mail.example.org": walked})
        self.assertEqual(self.walks(), 1)


@unittest.skipUnless(hasattr(os, "chflags"), "mail pin needs macOS chflags")
class PinHarvested(MailCase):
    harvested = ResolveByHeader.harvested

    def test_pin_locks_harvested_files_from_one_walk(self):
        one = self.harvested("dddd000000000001", b" <pin-0001@mail.example.org>")
        two = self.harvested("dddd000000000002", b" <pin-0002@mail.example.org>")
        with counting_glob() as glob:
            code, out, _ = self.run_cli("pin", "pin-0001@mail.example.org", "pin-0002@mail.example.org", "--apply")
        self.assertEqual((code, store_walks(glob)), (0, 1))
        self.assertIn("2 locked", out)
        self.assertTrue(store.is_locked(one) and store.is_locked(two))
        self.assertEqual(self.run_cli("pin", "--unpin", "pin-0001@mail.example.org", "--apply")[0], 0)
        self.assertFalse(store.is_locked(one))


class OneBadMessage(MailCase):
    """A message that makes Python's email parser raise is skipped, named and logged; the run ends."""

    harvested = ResolveByHeader.harvested

    def setUp(self):
        super().setUp()
        # sorted first, so the walk meets it before the good one
        self.junk = self.harvested("aaaa000000000001", f" {DEEP} <junk@x.example>".encode())
        self.good = self.harvested("aaaa000000000002", b" <good@x.example>")

    def test_resolve_finds_the_good_one_past_it_and_names_it(self):
        code, out, err = self.run_cli("resolve", "good@x.example")
        self.assertEqual((code, out.strip()), (0, str(self.good)), err)
        self.assertIn(str(self.junk), err)
        code, _, err = self.run_cli("resolve", "absent@x.example")
        self.assertEqual(code, 1)
        self.assertIn("could not be read, and it may be in one", err)
        (line, _) = self.logged("resolve.file")
        self.assertIn(f"level=warning event=resolve.file outcome=unreadable file={self.junk} "
                      f"from=alice@example.org to={OWNER} error=RecursionError at=mail_store.py:", line)
        self.assertRegex(line, r" at=mail_store\.py:\d+$")

    @unittest.skipUnless(hasattr(os, "chflags"), "mail pin needs macOS chflags")
    def test_pin_locks_the_good_one_past_it(self):
        code, out, err = self.run_cli("pin", "good@x.example", "--apply")
        self.assertEqual(code, 0, out + err)
        self.assertTrue(store.is_locked(self.good))
        self.assertIn(str(self.junk), err)
        self.assertEqual(len(self.logged("pin.file")), 1)

    @unittest.skipUnless(hasattr(os, "chflags"), "mail pin needs macOS chflags")
    def test_a_lock_that_fails_is_named_and_the_others_still_lock(self):
        other = self.harvested("aaaa000000000003", b" <other@x.example>")
        real = store.lock

        def lock(path):
            if path == self.good:
                raise PermissionError("denied")
            real(path)

        with mock.patch.object(store, "lock", side_effect=lock):
            code, out, err = self.run_cli("pin", "good@x.example", "other@x.example", "--apply")
        self.assertEqual(code, 1, out + err)
        self.assertTrue(store.is_locked(other))
        self.assertFalse(store.is_locked(self.good))
        self.assertIn(f"{self.good}  PermissionError: denied", err)

    def test_a_reply_to_a_message_past_it_is_still_threaded(self):
        found = store.resolve_many(["good@x.example"], self.root)
        self.assertEqual(found["good@x.example"], self.good)

    def test_search_names_a_file_it_could_not_read(self):
        with mock.patch.object(search_module, "_decoded", side_effect=ValueError("bad header")):
            code, out, err = self.run_cli("search", "--subject", "hi")
        self.assertEqual(code, 1)
        self.assertIn("2 unparseable skipped", out)
        self.assertIn(f"{self.junk}  ValueError: bad header", err)
        self.assertEqual(len(self.logged("search.file")), 2)

    def test_a_value_read_another_way_is_logged_as_a_fallback(self):
        bad = self.harvested("aaaa000000000004", b" <bad-date@x.example>", extra=b"Date: +0530\r\n")
        self.assertEqual(self.run_cli("search", "--subject", "hi")[0], 0)
        (line,) = self.logged("search.date")
        self.assertIn(f"level=info event=search.date outcome=fallback file={bad} "
                      f"from=alice@example.org to={OWNER} error=ValueError at=mail_eml.py:", line)
        self.assertNotIn("0530", line)  # the date is the message's, not the log's

    def test_a_typed_id_that_raises_is_named_on_screen_and_logged_without_it(self):
        code, _, err = self.run_cli("resolve", DEEP)
        self.assertEqual(code, 1)
        self.assertIn(f"{DEEP}  RecursionError: maximum recursion depth exceeded", err)
        (line,) = self.logged("resolve.id")
        self.assertRegex(line, r"level=warning event=resolve\.id outcome=unreadable error=RecursionError "
                               r"at=mail_store\.py:\d+$")

    @unittest.skipUnless(hasattr(os, "chflags"), "mail pin needs macOS chflags")
    def test_an_unpin_that_fails_is_named_and_the_others_still_unlock(self):
        other = self.harvested("aaaa000000000003", b" <other@x.example>")
        self.assertEqual(self.run_cli("pin", "good@x.example", "other@x.example", "--apply")[0], 0)
        real = store.unlock

        def unlock(path):
            if path == self.good:
                raise PermissionError("denied")
            real(path)

        with mock.patch.object(store, "unlock", side_effect=unlock):
            code, out, err = self.run_cli("pin", "--unpin", "good@x.example", "other@x.example", "--apply")
        self.assertEqual(code, 1, out + err)
        self.assertFalse(store.is_locked(other))
        self.assertTrue(store.is_locked(self.good))
        self.assertIn(f"{self.good}  PermissionError: denied", err)
        self.assertIn(f"event=pin.file outcome=unreadable file={self.good} from=alice@example.org "
                      f"to={OWNER} error=PermissionError", self.logged("pin.file")[-1])

    def test_a_manifest_line_that_does_not_parse_is_logged_by_its_shard(self):
        shard = write_manifest(self.root / OWNER, [], tail="not json\n")
        self.assertEqual(self.run_cli("resolve", "good@x.example")[0], 0)
        (line,) = self.logged("resolve.manifest")
        self.assertRegex(line, rf"outcome=unreadable file={re.escape(str(shard))} error=JSONDecodeError "
                               r"at=mail_store\.py:\d+$")

    def test_no_line_holds_mail_content(self):
        """A subject, body, header or date value, or an exception's message, never reaches the log."""
        self.harvested("aaaa000000000004", b" <bad-date@x.example>", extra=b"Date: SECRETDATE +0530\r\n",
                       body=b"SECRETBODY")
        with mock.patch.object(search_module, "_attachment_names", side_effect=ValueError("SECRETPART")):
            self.run_cli("search", "--query", "SECRETBODY")
        with mock.patch.object(search_module, "msg_date", side_effect=KeyError("SECRETCRASH")), \
                self.assertRaises(KeyError):
            self.run_cli("search", "--subject", "hi")
        text = self.log.read_text()
        self.assertEqual(len(self.logged("search.file")), 3)  # junk, good and bad-date, each by its file
        for secret in ("SECRET", "maximum recursion", "((("):
            self.assertNotIn(secret, text)
        crash = self.logged("qux-mail.end")[-1]  # the crash names the message it was reading
        self.assertIn(f"outcome=crashed file={self.junk} from=alice@example.org to={OWNER} error=KeyError "
                      "at=mail_search.py:", crash)

    def test_nothing_is_logged_outside_mail_py(self):
        store.resolve_many(["good@x.example"], self.root)
        self.assertFalse(self.log.exists())


class Log(MailCase):
    """Each refusal, crash and caught error is one line in wicket's log format (wicket's README, "Logs")."""

    def test_a_line_has_wickets_shape(self):
        created = datetime(2026, 11, 15, 13, 0, 3, tzinfo=timezone.utc).timestamp()
        with local_zone("America/New_York"):
            line = log_module.line("info", "fetch.search", {"matched": 40, "got": 23, "candidates": 17},
                                   created=created, pid=41205, host="vulcan.local")
        # wicket's README: 2026-11-15T08:00:03-05:00 vulcan wicket[41205]: account=you@gmail.com level=info
        # event=fetch.search matched=40 got=23 candidates=17 (qux-mail has no account)
        self.assertEqual(line, "2026-11-15T08:00:03-05:00 vulcan qux-mail[41205]: "
                               "level=info event=fetch.search matched=40 got=23 candidates=17")

    def test_a_value_is_quoted_and_escaped_so_it_never_breaks_the_line(self):
        line = log_module.line("info", "x.y", {"error": 'a "b"\nc\\d\u2028', "none": None, "empty": "", "on": True},
                               created=0, pid=1, host="h")
        self.assertTrue(line.endswith(' level=info event=x.y error="a \\"b\\"\\nc\\\\d\\u2028" on=true'), line)

    def test_a_refusal_and_a_crash_are_logged(self):
        code, _, _ = self.run_cli("resolve", "x@example.org", "--store", str(self.tmp / "nowhere"))
        self.assertEqual(code, 2)
        (line,) = self.logged("qux-mail.end")
        self.assertIn(f'level=error event=qux-mail.end outcome=refused exit=2 error="no mail root at {self.tmp}', line)

        def boom(args, paths):
            raise KeyError("boom")

        with mock.patch.dict(mail.VERBS, {"resolve": (boom, mail.print_resolve)}), self.assertRaises(KeyError):
            self.run_cli("resolve", "x@example.org")
        line = self.logged("qux-mail.end")[-1]
        self.assertIn("level=critical event=qux-mail.end outcome=crashed error=KeyError at=mail.py:", line)
        self.assertRegex(line, r" at=mail\.py:\d+$")
        self.assertEqual((self.log.stat().st_mode & 0o777, self.log.parent.stat().st_mode & 0o777), (0o600, 0o700))

    def test_a_log_that_cannot_be_written_warns_and_the_run_goes_on(self):
        blocker = self.tmp / "a-file"
        blocker.write_text("")
        for environ, warning in (({"ENINE_MAIL_LOG": str(blocker / "x.log")}, "could not write the log"),
                                 ({"ENINE_MAIL_LOG": ""}, "nothing logged: pass --log FILE or set ENINE_MAIL_LOG")):
            with mock.patch.dict(os.environ, environ):
                code, _, err = self.run_cli("resolve", "x@example.org", "--store", str(self.tmp / "nowhere"))
            self.assertEqual(code, 2)
            self.assertIn(warning, err)
            self.assertIn("refused: no mail root", err)

    def test_mail_eml_loads_by_path_as_delphi_loads_it(self):
        code = ("import importlib.util, sys; s = importlib.util.spec_from_file_location('mail_eml', sys.argv[1]); "
                "m = importlib.util.module_from_spec(s); s.loader.exec_module(m); "
                "print(m.decode_hdr('=?x?Q?y?='), m.msg_date(None) is None, 'mail_log' in sys.modules)")
        done = subprocess.run([sys.executable, "-I", "-c", code, sys.modules["mail_eml"].__file__],
                              capture_output=True, text=True, check=False)
        self.assertEqual((done.returncode, done.stdout.strip()), (0, "=?x?Q?y?= True False"), done.stderr)


@unittest.skipUnless(hasattr(os, "chflags"), "mail pin needs macOS chflags")
class Pin(MailCase):
    def setUp(self):
        super().setUp()
        self.path = self.filed()

    def test_a_dry_run_lists_what_would_lock_and_locks_nothing(self):
        code, out, _ = self.run_cli("pin", MSGID)
        self.assertEqual(code, 1)
        self.assertIn("would lock", out)
        self.assertFalse(store.is_locked(self.path))

    def test_apply_locks_and_check_then_passes(self):
        self.assertEqual(self.run_cli("pin", MSGID, "--check")[0], 1)
        self.assertEqual(self.run_cli("pin", MSGID, "--apply")[0], 0)
        self.assertTrue(store.is_locked(self.path))
        with self.assertRaises(PermissionError):
            self.path.unlink()
        # Idempotent: nothing is left to do, so the dry run and the check exit 0.
        self.assertEqual(self.run_cli("pin", MSGID, "--apply")[0], 0)
        self.assertEqual(self.run_cli("pin", MSGID)[0], 0)
        code, out, _ = self.run_cli("pin", MSGID, "--check")
        self.assertEqual(code, 0)
        self.assertIn("OK: all 1 .eml locked", out)

    def test_a_dangling_id_fails_every_mode(self):
        for mode in ((), ("--check",), ("--apply",)):
            code, out, err = self.run_cli("pin", MSGID, "missing@nowhere.example", *mode)
            self.assertEqual(code, 1, mode)
            self.assertIn("DANGLING  missing@nowhere.example", out + err)

    def test_unpin_is_a_dry_run_until_apply(self):
        self.run_cli("pin", MSGID, "--apply")
        code, out, _ = self.run_cli("pin", "--unpin", MSGID)
        self.assertEqual(code, 1)
        self.assertIn("would unlock", out)
        self.assertTrue(store.is_locked(self.path))
        self.assertEqual(self.run_cli("pin", "--unpin", MSGID, "--apply")[0], 0)
        self.assertFalse(store.is_locked(self.path))
        self.assertEqual(self.run_cli("pin", "--unpin", MSGID)[0], 0)  # nothing left to unlock

    def test_bad_combinations_are_refused(self):
        for argv in (("pin",), ("pin", MSGID, "--unpin", MSGID), ("pin", MSGID, "--check", "--apply"),
                     ("pin", "--unpin", MSGID, "--check")):
            code, _, err = self.run_cli(*argv)
            self.assertEqual(code, 2, argv)
            self.assertIn("refused:", err)
        self.assertFalse(store.is_locked(self.path))


class PinOffMacos(MailCase):
    def test_pin_refuses_without_chflags(self):
        saved = getattr(os, "chflags", None)
        if saved is not None:
            del os.chflags
        try:
            code, _, err = self.run_cli("pin", MSGID)
        finally:
            if saved is not None:
                os.chflags = saved
        self.assertEqual(code, 2)
        self.assertIn("macOS user-immutable flag", err)


class GetBody(unittest.TestCase):
    """mail_eml.get_body: delphi imports it by name, on a message parsed with policy.default."""

    def parse(self, raw):
        return email.message_from_bytes(raw, policy=email.policy.default)

    ALTERNATIVE = (b"From: alice@example.org\r\nTo: bob@example.net\r\nSubject: hi\r\nMIME-Version: 1.0\r\n"
                   b'Content-Type: multipart/alternative; boundary="b"\r\n\r\n'
                   b"--b\r\nContent-Type: text/plain; charset=utf-8\r\n\r\nthe plain body\r\n"
                   b"--b\r\nContent-Type: text/html; charset=utf-8\r\n\r\n<p>the html body</p>\r\n--b--\r\n")

    def test_text_is_the_plain_body_and_html_the_html_body(self):
        msg = self.parse(self.ALTERNATIVE)
        get_body = sys.modules["mail_eml"].get_body
        self.assertEqual(get_body(msg).strip(), "the plain body")
        self.assertEqual(get_body(msg, type="text").strip(), "the plain body")
        self.assertEqual(get_body(msg, type="html").strip(), "<p>the html body</p>")

    def test_an_attached_text_file_is_not_the_body(self):
        raw = (b"From: alice@example.org\r\nSubject: hi\r\nMIME-Version: 1.0\r\n"
               b'Content-Type: multipart/mixed; boundary="m"\r\n\r\n'
               b'--m\r\nContent-Type: text/plain\r\nContent-Disposition: attachment; filename="notes.txt"\r\n\r\n'
               b"the attached file\r\n"
               b"--m\r\nContent-Type: text/plain\r\n\r\nthe real body\r\n--m--\r\n")
        self.assertEqual(sys.modules["mail_eml"].get_body(self.parse(raw)).strip(), "the real body")

    def test_a_missing_type_is_an_empty_string(self):
        raw = b"From: alice@example.org\r\nSubject: hi\r\nContent-Type: text/plain\r\n\r\nonly plain\r\n"
        get_body = sys.modules["mail_eml"].get_body
        self.assertEqual(get_body(self.parse(raw), type="html"), "")
        self.assertEqual(get_body(self.parse(raw)).strip(), "only plain")

    def test_json_lists_every_text_part_with_attachments_marked(self):
        raw = (b"From: alice@example.org\r\nSubject: hi\r\nMIME-Version: 1.0\r\n"
               b'Content-Type: multipart/mixed; boundary="m"\r\n\r\n'
               b'--m\r\nContent-Type: multipart/alternative; boundary="a"\r\n\r\n'
               b"--a\r\nContent-Type: text/plain\r\n\r\nthe plain body\r\n"
               b"--a\r\nContent-Type: text/html\r\n\r\n<p>the html body</p>\r\n--a--\r\n"
               b'--m\r\nContent-Type: text/plain\r\nContent-Disposition: attachment; filename="notes.txt"\r\n\r\n'
               b"the attached file\r\n"
               b"--m\r\nContent-Type: image/png\r\nContent-Disposition: attachment; filename=\"x.png\"\r\n\r\nxx\r\n--m--\r\n")
        parts = json.loads(sys.modules["mail_eml"].get_body(self.parse(raw), type="json"))
        self.assertEqual([(p["type"], p["content"].strip(), p["attachment"], p["filename"], p["depth"]) for p in parts], [
            ("text/plain", "the plain body", False, None, 0),
            ("text/html", "<p>the html body</p>", False, None, 0),
            ("text/plain", "the attached file", True, "notes.txt", 0),
        ])

    def test_json_reaches_into_an_attached_message_and_gives_its_depth(self):
        inner = (b"From: shop@example.com\r\nSubject: Order 4512\r\nMIME-Version: 1.0\r\n"
                 b'Content-Type: multipart/alternative; boundary="i"\r\n\r\n'
                 b"--i\r\nContent-Type: text/plain\r\n\r\nYour order 4512\r\n"
                 b"--i\r\nContent-Type: text/html\r\n\r\n<p>Your order 4512</p>\r\n--i--\r\n")
        raw = (b"From: alice@example.org\r\nSubject: Fwd: Order\r\nMIME-Version: 1.0\r\n"
               b'Content-Type: multipart/mixed; boundary="m"\r\n\r\n'
               b"--m\r\nContent-Type: text/plain\r\n\r\nsee attached\r\n"
               b'--m\r\nContent-Type: message/rfc822\r\nContent-Disposition: attachment; filename="order.eml"\r\n\r\n'
               + inner + b"\r\n--m--\r\n")
        msg = self.parse(raw)
        parts = json.loads(sys.modules["mail_eml"].get_body(msg, type="json"))
        self.assertEqual([(p["content"].strip(), p["depth"]) for p in parts],
                         [("see attached", 0), ("Your order 4512", 1), ("<p>Your order 4512</p>", 1)])
        self.assertEqual(sys.modules["mail_eml"].get_body(msg).strip(), "see attached")

    def test_json_of_a_message_without_text_is_an_empty_list(self):
        raw = b"From: alice@example.org\r\nSubject: hi\r\nContent-Type: image/png\r\n\r\nxx\r\n"
        self.assertEqual(sys.modules["mail_eml"].get_body(self.parse(raw), type="json"), "[]")

    def test_another_type_is_refused(self):
        with self.assertRaises(ValueError):
            sys.modules["mail_eml"].get_body(self.parse(self.ALTERNATIVE), type="plain")

    def test_the_seven_names_delphi_imports_stay(self):
        eml = sys.modules["mail_eml"]
        for name in ("decode_hdr", "msg_date", "html_to_text", "_decode_part", "body_text", "account_dirs", "get_body"):
            self.assertTrue(callable(getattr(eml, name)), name)
        self.assertFalse(hasattr(eml, "body_parts"))


class MailDates(unittest.TestCase):
    """A "-0000" Date is UTC (RFC 5322 3.3), the same instant as "+0000", on any machine."""

    MINUS = "Mon, 1 Jun 2026 20:00:00 -0000"
    PLUS = "Mon, 1 Jun 2026 20:00:00 +0000"

    def test_msg_date_reads_minus_0000_as_utc_not_local_time(self):
        eml = sys.modules["mail_eml"]
        with local_zone("Asia/Kolkata"):
            minus = eml.msg_date(email.message_from_string(f"Date: {self.MINUS}\n\nb\n"))
            plus = eml.msg_date(email.message_from_string(f"Date: {self.PLUS}\n\nb\n"))
        self.assertEqual(minus, plus)
        self.assertEqual(minus[0], email.utils.parsedate_to_datetime(self.PLUS).timestamp())

    def test_msg_date_day_is_the_senders_calendar_day(self):
        """The day is the Date's own calendar day; the epoch is the instant. 23:00 +0900 on 1 June
        is 14:00 UTC, which is 2 June in Auckland (+12); 02:00 +0900 on 2 June is 17:00 UTC on 1 June."""
        eml = sys.modules["mail_eml"]
        cases = (("Mon, 1 Jun 2026 23:00:00 +0900", "Mon, 1 Jun 2026 14:00:00 +0000", "2026-06-01"),
                 ("Tue, 2 Jun 2026 02:00:00 +0900", "Mon, 1 Jun 2026 17:00:00 +0000", "2026-06-02"))
        for when, utc, day in cases:
            msg = email.message_from_string(f"Date: {when}\n\nb\n")
            instant = email.utils.parsedate_to_datetime(utc).timestamp()
            for zone in ("Pacific/Auckland", "Asia/Kolkata", "America/Los_Angeles"):
                with self.subTest(when=when, zone=zone), local_zone(zone):
                    self.assertEqual(eml.msg_date(msg), (instant, day))


class CommandLine(MailCase):
    def test_no_arguments_prints_the_help_and_exits_2(self):
        code, out, _ = self.run_cli()
        self.assertEqual(code, 2)
        self.assertIn("Usage", out)
        for verb in mail.VERBS:
            self.assertIn(f"mail.py {verb}", out)

    def test_every_verb_takes_json(self):
        required = {"resolve": ["x"], "configure": ["example.com", "--service", "fastmail"],
                    "delete": ["x"], "settle": ["x", "--not-sent"]}
        for verb in mail.VERBS:
            argv = [verb, *required.get(verb, [])]
            self.assertTrue(mail.parser().parse_args([*argv, "--json"]).json, verb)


if __name__ == "__main__":
    unittest.main()
