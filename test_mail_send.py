"""Tests for mail.py draft and send: build a draft, show it, send it through a stubbed SES.
Run: python3 -m unittest test_mail_send

The drafts folder, the sent log, the sender config and the mail store sit in MailCase's
temp dir, and subprocess.run is replaced, so no test reads the operator's config or reaches AWS.
"""

import base64
import json
import re
import stat
import subprocess
import unittest
import uuid
from unittest import mock

from test_mail import MailCase, send_module, stem

SENDERS = """
[defaults]
region   = "us-east-1"
bcc      = "owner@{domain}"
reply_to = "owner@{domain}"
name     = "Mail Desk"

[domains."example.org"]
profile = "ses-test"

[domains."east2.example"]
profile = "ses-test"
region  = "us-east-2"

[domains."old.example"]
profile    = "ses-test"
deprecated = true
"""

# A Message-ID long enough that the default email policy would fold or encode it.
LONG_ID = "<test" + "x" * 90 + "@mail.example.com>"


class SendCase(MailCase):
    def setUp(self):
        super().setUp()
        self.senders.write_text(SENDERS, encoding="utf-8")
        self.body = self.tmp / "body.txt"
        self.body.write_text("Hello.\n", encoding="utf-8")
        self.calls = []
        self.ses = {"returncode": 0, "stdout": '{"MessageId": "0100abc-000000"}'}
        patcher = mock.patch.object(send_module.subprocess, "run", self.fake_run)
        patcher.start()
        self.addCleanup(patcher.stop)

    def fake_run(self, command, **_):
        """SES as `aws sesv2 send-email` answers; each call's command and input are recorded."""
        source = command[command.index("--cli-input-json") + 1]
        with open(source.removeprefix("file://"), encoding="utf-8") as fh:
            self.calls.append({"command": command, "request": json.load(fh)})
        return subprocess.CompletedProcess(command, self.ses["returncode"], self.ses["stdout"], "denied")

    def build(self, **overrides):
        args = {"sender": "Mail Desk <desk@example.org>", "to": ["Bob Baker <bob@example.net>"], "cc": [],
                "bcc": [], "reply_to": [], "subject": "A subject", "body": self.body, "attach": [],
                "in_reply_to": None}
        args.update(overrides)
        return send_module.build(senders=self.senders, drafts=self.drafts, sent=self.sent, store=self.root, **args)

    def path(self, d, suffix):
        """The file of the edit `d`: its .eml or its .json."""
        return self.drafts / d["id"] / f"{d['edit']}{suffix}"

    def change(self, d, field, value):
        """Set one field of an edit's sidecar, as a hand edit would."""
        meta = json.loads(self.path(d, ".json").read_text(encoding="utf-8"))
        meta[field] = value
        self.path(d, ".json").write_text(json.dumps(meta), encoding="utf-8")

    def state(self, d):
        return send_module.draft(self.drafts, d["id"])["state"]

    def stuck(self, **overrides):
        """A draft left `sending`: aws exited 0 and printed no MessageId."""
        d = self.build(**overrides)
        with mock.patch.dict(self.ses, stdout="not json"):
            self.assertEqual(self.run_cli("send", d["ref"], "--apply")[0], 2)
        self.assertEqual(self.state(d), "sending")
        return d

    def message_argv(self, *extra):
        return ["--from", "desk@example.org", "--to", "bob@example.net", "--subject", "S",
                "--body", str(self.body), *extra]

    def store_eml(self, message_id, references):
        raw = (f"From: bob@example.net\r\nTo: desk@example.org\r\nMessage-ID: {message_id}\r\n"
               f"References: {references}\r\nSubject: hi\r\n\r\nbody\r\n").encode()
        folder = self.tmp / "mail" / "acct" / "messages" / "2026" / "10"
        folder.mkdir(parents=True)
        (folder / f"{stem(raw)}.eml").write_bytes(raw)


def head_lines(d):
    return dict(line.split(": ", 1) for line in d["head"].splitlines())


class Build(SendCase):
    def test_build_writes_edit_1_private_with_bcc_only_in_destinations(self):
        d = self.build()
        head = head_lines(d)
        self.assertEqual((d["ref"], d["state"]), (f"{d['id']}/1", "draft"))
        self.assertEqual(d["bcc"], ["owner@example.org"])
        self.assertNotIn("Bcc", head)
        self.assertNotIn("Message-ID", head)
        self.assertEqual(head["Reply-To"], "owner@example.org")
        self.assertEqual((d["profile"], d["region"]), ("ses-test", "us-east-1"))
        self.assertEqual(d["text"], "Hello.\n")
        for path in (self.path(d, ".eml"), self.path(d, ".json")):
            self.assertEqual(stat.S_IMODE(path.stat().st_mode), 0o600)
        for folder in (self.drafts / d["id"], self.drafts, self.drafts.parent):
            self.assertEqual(stat.S_IMODE(folder.stat().st_mode), 0o700)
        self.assertFalse((self.tmp / "mail").exists())

    def test_a_bare_from_address_gets_the_default_name(self):
        self.assertEqual(head_lines(self.build(sender="desk@example.org"))["From"], "Mail Desk <desk@example.org>")

    def test_a_from_with_its_own_name_keeps_it(self):
        self.assertEqual(head_lines(self.build(sender="Other <desk@example.org>"))["From"],
                         "Other <desk@example.org>")

    def test_reply_to_flag_replaces_the_default(self):
        d = self.build(reply_to=["alice@example.org", "carol@example.net"])
        self.assertEqual(head_lines(d)["Reply-To"], "alice@example.org, carol@example.net")

    def test_region_falls_back_to_defaults_unless_the_domain_sets_one(self):
        self.assertEqual(self.build()["region"], "us-east-1")
        self.assertEqual(self.build(sender="desk@east2.example")["region"], "us-east-2")

    def test_deprecated_and_unknown_domains_are_refused(self):
        for sender in ("desk@old.example", "desk@unknown.example"):
            with self.assertRaises(send_module.Refusal, msg=sender):
                self.build(sender=sender)
        self.assertFalse(self.drafts.exists())

    def test_a_missing_sender_config_is_refused(self):
        (self.tmp / "senders.toml").unlink()
        with self.assertRaises(send_module.Refusal) as caught:
            self.build()
        self.assertIn("no sender config", str(caught.exception))

    def test_default_bcc_is_skipped_when_already_a_recipient(self):
        d = self.build(cc=["owner@example.org"], bcc=["dan@example.net"])
        self.assertEqual((d["bcc"], d["cc"]), (["dan@example.net"], ["owner@example.org"]))

    def assertRefusedAlone(self, argv, starts):
        """draft and send each refuse `argv` with exit 2, one line starting `starts`, no draft."""
        for verb in ("draft", "send"):
            code, out, err = self.run_cli(verb, *argv)
            self.assertEqual((code, out), (2, ""), (verb, argv))
            self.assertTrue(err.startswith(f"refused: {starts}"), (verb, argv, err))
            self.assertNotIn("Traceback", err)
            self.assertEqual(err.count("\n"), 1, (verb, argv, err))
        self.assertFalse(self.drafts.exists())

    def with_flag(self, flag, value):
        """The message args with `flag` set to `value`, replacing it when already there."""
        argv = self.message_argv()
        if flag in argv:
            argv[argv.index(flag) + 1] = value
        else:
            argv += [flag, value]
        return argv

    def test_a_line_break_in_a_header_is_refused_with_exit_2_and_no_traceback(self):
        self.assertRefusedAlone(self.with_flag("--subject", "S\r\nBcc: eve@example.net"), "Subject ")
        for flag, value in (("--to", "bob@example.net\nBcc: eve@example.net"),
                            ("--cc", "carol@example.net\rBcc: eve@example.net"),
                            ("--reply-to", "carol@example.net\nBcc: eve@example.net")):
            self.assertRefusedAlone(self.with_flag(flag, value), f"{flag} ")

    def test_a_malformed_address_is_refused_never_dropped_or_kept(self):
        """A line break of any kind, or a value that is not local@domain, in an address flag is
        refused; before, --bcc 'dan@example.net\\r\\nX-Evil: 1' drafted with no Bcc at all."""
        for brk in ("\r\n", "\n", "\r", "\u2028", "\u2029", "\x85"):
            for flag in ("--from", "--to", "--cc", "--bcc"):
                value = f"dan@example.net{brk}X-Evil: 1"
                self.assertRefusedAlone(self.with_flag(flag, value), f"{flag} {value!r}: holds a line break")
        for flag, value in (("--to", "not an address"), ("--cc", "carol"), ("--bcc", "dan"),
                            ("--bcc", "@example.net"), ("--from", "desk@example.org, eve@example.org")):
            argv = self.with_flag(flag, value)
            if flag == "--to":
                argv += ["--to", "bob@example.net"]
            self.assertRefusedAlone(argv, f"{flag} {value!r}: ")
        d = self.build(cc=["Carol <carol@example.net>, dan@example.net"], bcc=["Eve <eve@example.net>"])
        self.assertEqual(d["cc"], ["carol@example.net", "dan@example.net"])
        self.assertEqual(d["bcc"], ["owner@example.org", "eve@example.net"])

    def test_a_line_break_in_in_reply_to_is_refused_not_folded_into_the_header(self):
        self.root.mkdir()
        self.assertRefusedAlone(self.with_flag("--in-reply-to", "a@b\r\nBcc: eve@example.net"),
                                "--in-reply-to 'a@b\\r\\nBcc: eve@example.net': holds a line break")

    def test_a_line_break_in_an_attachment_name_is_dropped(self):
        for brk in ("\r\n", "\n", "\u2028", "\x85"):
            path = self.tmp / f"report{brk}.pdf"
            path.write_bytes(b"%PDF-1.4\n")
            d = self.build(attach=[path])
            self.assertEqual(d["attachments"], ["report.pdf"], repr(brk))
            raw = self.path(d, ".eml").read_bytes()
            self.assertIn(b'Content-Type: application/pdf', raw)
            self.assertIn(b'filename="report.pdf"', raw)
            path.unlink()

    def test_no_header_is_folded_or_encoded(self):
        self.store_eml(LONG_ID, "<a" + "y" * 80 + "@example.net>")
        subject = ("Re: " + "a long subject line that runs well past seventy-eight " * 2).strip()
        d = self.build(subject=subject, in_reply_to=LONG_ID)
        self.assertNotIn("=?", d["head"])
        self.assertFalse(any(line[:1].isspace() for line in d["head"].splitlines()))
        self.assertEqual(head_lines(d)["Subject"], subject)


class ListUnsubscribe(SendCase):
    """`list_unsubscribe` in the sender config puts a List-Unsubscribe header on every draft."""

    def set_key(self, table, value):
        """Add `list_unsubscribe` to one table of the sender config, as a TOML literal string."""
        text = SENDERS.replace(f"[{table}]\n", f"[{table}]\nlist_unsubscribe = '''{value}'''\n")
        self.assertNotEqual(text, SENDERS)
        self.senders.write_text(text, encoding="utf-8")

    def raw_lines(self, **overrides):
        """The List-Unsubscribe lines of a new draft, from the bytes SES gets."""
        head = self.path(self.build(**overrides), ".eml").read_bytes().split(b"\r\n\r\n", 1)[0]
        return [line for line in head.split(b"\r\n") if b"unsubscribe" in line.lower()]

    def test_the_domains_own_value_gives_the_exact_header_line(self):
        self.set_key('domains."example.org"', "alice@example.org")
        self.assertEqual(self.raw_lines(),
                         [b"List-Unsubscribe: <mailto:alice@example.org?subject=unsubscribe>"])
        self.assertEqual(self.raw_lines(sender="desk@east2.example"), [])

    def test_it_falls_back_to_defaults_with_the_domain_filled_in(self):
        self.set_key("defaults", "alice@{domain}")
        self.assertEqual(self.raw_lines(sender="desk@east2.example"),
                         [b"List-Unsubscribe: <mailto:alice@east2.example?subject=unsubscribe>"])

    def test_it_adds_one_line_and_unset_leaves_the_bytes_as_they_were(self):
        with mock.patch.object(send_module.email.utils, "formatdate", lambda **_: "Sat, 12 Dec 2026 10:00:00 +0000"):
            unset = self.path(self.build(), ".eml").read_bytes()
            self.set_key("defaults", "alice@{domain}")
            with_key = self.path(self.build(), ".eml").read_bytes()
        self.assertEqual(unset, (
            b"From: Mail Desk <desk@example.org>\r\nTo: Bob Baker <bob@example.net>\r\n"
            b"Reply-To: owner@example.org\r\nSubject: A subject\r\n"
            b"Date: Sat, 12 Dec 2026 10:00:00 +0000\r\nContent-Type: text/plain; charset=\"utf-8\"\r\n"
            b"Content-Transfer-Encoding: 7bit\r\nMIME-Version: 1.0\r\n\r\nHello.\r\n"))
        line = b"List-Unsubscribe: <mailto:alice@example.org?subject=unsubscribe>\r\n"
        self.assertEqual(with_key.count(line), 1)
        self.assertEqual(with_key.replace(line, b""), unset)

    def test_special_characters_are_encoded_and_a_long_address_is_not_folded(self):
        long = "a" * 60 + "@" + "b" * 60 + ".example.org"
        for address, encoded in (("a?b&c%d+e@example.org", b"a%3Fb%26c%25d%2Be@example.org"),
                                 ('"a@b c"@example.org', b"%22a%40b%20c%22@example.org"),
                                 ("\u00e9@example.org", b"%C3%A9@example.org"), (long, long.encode())):
            self.set_key("defaults", address)
            self.assertEqual(self.raw_lines(),
                             [b"List-Unsubscribe: <mailto:" + encoded + b"?subject=unsubscribe>"])

    def test_anything_but_one_plain_address_is_refused(self):
        for value, why in (("nobody", "not an address"), ("", "not an address"),
                           ("alice@example.org\nBcc: eve@example.net", "holds a line break"),
                           ("alice@example.org, bob@example.org", "not one plain address"),
                           ("Alice <alice@example.org>", "not one plain address"),
                           ("mailto:alice@example.org", "not one plain address")):
            self.set_key("defaults", value)
            code, out, err = self.run_cli("draft", *self.message_argv())
            self.assertEqual((code, out), (2, ""), value)
            self.assertEqual(err, f"refused: sender config {self.senders}: list_unsubscribe {value!r}: {why}\n")
        self.assertFalse(self.drafts.exists())


class AddressSources(SendCase):
    """Every sender and recipient address that reaches a draft or a send is checked, whatever
    its source, and a bad one is refused with exit 2 and one line naming where it came from."""

    def refused(self, argv, starts):
        code, out, err = self.run_cli(*argv)
        self.assertEqual((code, out), (2, ""), argv)
        self.assertTrue(err.startswith(f"refused: {starts}"), (argv, err))
        self.assertEqual(err.count("\n"), 1, (argv, err))

    def with_defaults(self, key, value):
        """The sender config with its [defaults] `key` set to the TOML string `value`."""
        text = re.sub(rf"^{key} *=.*$", lambda _: f'{key} = "{value}"', SENDERS, count=1, flags=re.M)
        self.assertIn(f'{key} = "{value}"', text)
        self.senders.write_text(text, encoding="utf-8")

    def test_the_sender_config_bcc(self):
        for value, why in (("owner@{domain}\\r\\nX-Evil: 1", "holds a line break"), ("owner", "not an address")):
            self.with_defaults("bcc", value)
            self.refused(["draft", *self.message_argv()], f"sender config {self.senders}: bcc ")
            self.assertIn(why, self.run_cli("draft", *self.message_argv())[2])
        self.assertFalse(self.drafts.exists())

    def test_the_sender_config_reply_to(self):
        for value, why in (("desk\\nBcc: eve@example.net", "holds a line break"), ("nobody", "not an address")):
            self.with_defaults("reply_to", value)
            self.refused(["draft", *self.message_argv()], f"sender config {self.senders}: reply_to ")
            self.assertIn(why, self.run_cli("draft", *self.message_argv())[2])
        self.assertFalse(self.drafts.exists())

    def test_the_sender_config_name(self):
        self.with_defaults("name", "Desk\\r\\nBcc: eve@example.net")
        self.refused(["draft", *self.message_argv()],
                     f"sender config {self.senders}: name 'Desk\\r\\nBcc: eve@example.net': holds a line break")
        self.assertFalse(self.drafts.exists())

    def assertWillNotSend(self, d, starts, why):
        """`d` holds a bad address: shown with the problem (exit 1), not sent (exit 2)."""
        ref = d["ref"]
        code, out, _ = self.run_cli("draft", ref)
        self.assertEqual(code, 1)
        self.assertIn(f"draft {ref} (draft)", out)
        self.assertIn(f"Will not send draft {ref}: {starts}", out)
        self.assertIn(why, out)
        self.assertEqual(self.run_cli("send", ref)[0], 2)
        self.refused(("send", ref, "--apply"), f"will not send draft {ref}: {starts}")
        self.assertEqual(self.state(d), "draft")
        self.assertEqual(self.calls, [])

    def test_a_saved_drafts_sidecar(self):
        for field, value, why in (("bcc", ["eve@example.net\r\nX: 1"], "holds a line break"),
                                  ("to", ["bob"], "not an address"), ("cc", None, "not an address"),
                                  ("from", "desk@example.org, eve@example.org", "more than one address")):
            d = self.build()
            self.change(d, field, value)
            self.assertWillNotSend(d, f"{self.path(d, '.json')}: {field} ", why)

    def test_a_saved_drafts_headers(self):
        for old, new, header in ((b"To: Bob Baker <bob@example.net>", b"To: bob", "To"),
                                 (b"From: Mail Desk <desk@example.org>", b"From: desk", "From"),
                                 (b"Reply-To: owner@example.org", b"Reply-To: nobody", "Reply-To")):
            d = self.build()
            eml_path = self.path(d, ".eml")
            raw = eml_path.read_bytes()
            self.assertIn(old, raw)
            eml_path.write_bytes(raw.replace(old, new))
            self.assertWillNotSend(d, f"{eml_path}: {header} ", "not an address")

    def test_good_addresses_from_every_source_still_send(self):
        self.with_defaults("bcc", "Archive <archive@{domain}>")
        d = self.build(to=['"Baker, Bob" <bob@example.net>'], cc=["Carol <carol@example.net>, dan@example.net"])
        self.assertEqual(d["bcc"], ["archive@example.org"])
        self.assertEqual(self.run_cli("send", d["ref"])[0], 1)
        self.assertEqual(self.run_cli("send", d["ref"], "--apply")[0], 0)
        self.assertEqual(self.calls[0]["request"]["Destination"]["BccAddresses"], ["archive@example.org"])


class BadSavedDraft(SendCase):
    """A saved draft with a bad address is listed, shown and fixable; only sending is refused."""

    def setUp(self):
        super().setUp()
        self.good, self.bad = self.build(subject="good"), self.build(subject="bad")
        self.change(self.bad, "bcc", ["eve@example.net\r\nX: 1"])
        self.why = f"{self.path(self.bad, '.json')}: bcc 'eve@example.net\\r\\nX: 1': holds a line break"

    def test_the_list_shows_every_draft_and_marks_the_bad_one(self):
        code, out, err = self.run_cli("draft")
        self.assertEqual((code, err), (0, ""))
        lines = out.splitlines()
        self.assertTrue(lines[0].startswith(f"draft {self.bad['ref']}") and "bad" in lines[0], out)
        self.assertEqual(lines[1].strip(), f"will not send: {self.why}")
        self.assertTrue(lines[2].startswith(f"draft {self.good['ref']}") and "good" in lines[2], out)
        result = json.loads(self.run_cli("draft", "--json")[1])
        self.assertEqual([d["problem"] for d in result["drafts"]], [self.why, None])

    def test_draft_shows_the_bad_draft_then_the_problem(self):
        code, out, err = self.run_cli("draft", self.bad["id"])
        self.assertEqual((code, err), (1, ""))
        self.assertTrue(out.startswith(f"draft {self.bad['ref']} (draft)"), out)
        self.assertIn("bcc:  eve@example.net\r\nX: 1", out)
        self.assertTrue(out.rstrip("\n").endswith(f"Will not send draft {self.bad['ref']}: {self.why}"), out)
        self.assertNotIn("send it with", out)
        self.assertEqual(self.run_cli("draft", self.good["id"])[0], 0)

    def test_send_shows_the_bad_draft_and_says_it_will_not_send(self):
        code, out, err = self.run_cli("send", self.bad["ref"])
        self.assertEqual((code, err), (2, ""))
        self.assertTrue(out.startswith(f"draft {self.bad['ref']} (draft)"), out)
        self.assertTrue(out.rstrip("\n").endswith(f"Will not send draft {self.bad['ref']}: {self.why}"), out)
        self.assertNotIn("Dry run", out)
        self.assertEqual(self.run_cli("send", self.good["ref"])[0], 1)

    def test_send_apply_refuses_the_bad_draft_and_nothing_reaches_ses(self):
        code, out, err = self.run_cli("send", self.bad["ref"], "--apply")
        self.assertEqual((code, out), (2, ""))
        self.assertEqual(err, f"refused: will not send draft {self.bad['ref']}: {self.why}\n")
        self.assertEqual(self.calls, [])
        self.assertEqual(self.state(self.bad), "draft")
        self.assertFalse(self.sent.exists())

    def test_a_bad_draft_is_fixed_by_the_next_edit(self):
        code, out, _ = self.run_cli("draft", self.bad["id"], *self.message_argv())
        self.assertEqual(code, 0, out)
        self.assertEqual(self.run_cli("send", f"{self.bad['id']}/2", "--apply")[0], 0)
        self.assertEqual(self.calls[0]["request"]["Destination"]["BccAddresses"], ["owner@example.org"])


class Threading(SendCase):
    def test_threading_from_the_store(self):
        self.store_eml(LONG_ID, "<root@example.net>")
        head = head_lines(self.build(in_reply_to=LONG_ID.strip("<>")))
        self.assertEqual(head["In-Reply-To"], LONG_ID)
        self.assertEqual(head["References"], f"<root@example.net> {LONG_ID}")

    def test_threading_from_the_manifest_before_any_harvest(self):
        self.sent.parent.mkdir(parents=True)
        line = {"message_id": "<abc@email.amazonses.com>", "references": "<root@example.org>"}
        self.sent.write_text(json.dumps(line) + "\n", encoding="utf-8")
        head = head_lines(self.build(in_reply_to="abc@email.amazonses.com"))
        self.assertEqual(head["In-Reply-To"], "<abc@email.amazonses.com>")
        self.assertEqual(head["References"], "<root@example.org> <abc@email.amazonses.com>")

    def test_threading_from_the_bare_id(self):
        self.root.mkdir()
        head = head_lines(self.build(in_reply_to="nowhere@example.net"))
        self.assertEqual(head["In-Reply-To"], "<nowhere@example.net>")
        self.assertEqual(head["References"], "<nowhere@example.net>")

    def test_a_reply_against_a_missing_store_is_refused(self):
        code, out, err = self.run_cli("draft", *self.message_argv("--in-reply-to", "nowhere@example.net"))
        self.assertEqual((code, out), (2, ""))
        self.assertEqual(err, f"refused: no mail root at {self.root}\n")
        self.assertFalse(self.drafts.exists())


class Apply(SendCase):
    def test_apply_sends_the_draft_bytes_records_one_line_and_removes_it(self):
        attachment = self.tmp / "a.pdf"
        attachment.write_bytes(b"%PDF-1.4\n")
        d = self.build(cc=["carol@example.net"], attach=[attachment])
        raw = self.path(d, ".eml").read_bytes()
        code, out, err = self.run_cli("send", d["ref"], "--apply")
        self.assertEqual((code, err), (0, ""))
        self.assertIn("sent  <0100abc-000000@email.amazonses.com>  A subject", out)
        (call,) = self.calls
        request = call["request"]
        self.assertEqual(call["command"][:7],
                         ["aws", "sesv2", "send-email", "--profile", "ses-test", "--region", "us-east-1"])
        self.assertNotIn("FromEmailAddress", request)  # SES would drop From's display name
        self.assertEqual(request["Destination"], {"ToAddresses": ["bob@example.net"],
                                                  "CcAddresses": ["carol@example.net"],
                                                  "BccAddresses": ["owner@example.org"]})
        self.assertEqual(base64.b64decode(request["Content"]["Raw"]["Data"]), raw)
        lines = self.sent.read_text(encoding="utf-8").splitlines()
        self.assertEqual(len(lines), 1)
        line = json.loads(lines[0])
        self.assertEqual(line["message_id"], "<0100abc-000000@email.amazonses.com>")
        self.assertEqual((line["ses_id"], line["draft"]), ("0100abc-000000", d["ref"]))
        self.assertEqual(line["attachments"], ["a.pdf"])
        self.assertEqual(line["reply_to"], ["owner@example.org"])
        self.assertEqual(stat.S_IMODE(self.sent.stat().st_mode), 0o600)
        self.assertEqual(list(self.drafts.iterdir()), [])
        self.assertFalse((self.tmp / "mail").exists())

    def test_ses_failure_returns_the_draft_to_draft(self):
        d = self.build()
        self.ses["returncode"] = 254
        code, _, err = self.run_cli("send", d["ref"], "--apply")
        self.assertEqual(code, 2)
        self.assertIn(f"SES refused draft {d['id']} (aws exit 254): denied", err)
        self.assertEqual(self.state(d), "draft")
        self.assertFalse(self.sent.exists())
        self.assertEqual(sorted(p.name for p in (self.drafts / d["id"]).iterdir()), ["1.eml", "1.json"])

    def test_aws_that_cannot_run_returns_the_draft_to_draft(self):
        d = self.build()
        with mock.patch.object(send_module.subprocess, "run", side_effect=FileNotFoundError("aws")):
            self.assertIn("could not run aws", self.run_cli("send", d["ref"], "--apply")[2])
        self.assertEqual(sorted(p.name for p in (self.drafts / d["id"]).iterdir()), ["1.eml", "1.json"])

    def test_no_message_id_leaves_the_draft_sending_so_it_cannot_go_twice(self):
        d = self.stuck()
        code, _, err = self.run_cli("send", d["ref"], "--apply")
        self.assertEqual(code, 2)
        self.assertIn("marked 'sending'", err)
        self.assertEqual(len(self.calls), 1)
        self.assertEqual(self.run_cli("send", d["ref"])[0], 2)  # the dry run says the same

    def test_a_second_send_while_the_first_is_at_ses_is_refused(self):
        d, inner = self.build(), []

        def slow(command, **kwargs):
            inner.append(self.run_cli("send", d["ref"], "--apply"))
            return self.fake_run(command, **kwargs)

        with mock.patch.object(send_module.subprocess, "run", slow):
            self.assertEqual(self.run_cli("send", d["ref"], "--apply")[0], 0)
        self.assertEqual(inner[0][0], 2)
        self.assertEqual(len(self.calls), 1)

    def test_a_missing_draft_is_refused(self):
        code, _, err = self.run_cli("send", f"{uuid.uuid7()}/1", "--apply")
        self.assertEqual(code, 2)
        self.assertIn("it was sent or deleted, or never made", err)
        self.assertEqual(self.calls, [])


class Identity(SendCase):
    """An ID names one draft for good, and ID/EDIT one text of it."""

    def test_repeating_a_send_never_sends_another_draft(self):
        alice = self.build(to=["alice@example.net"])
        self.assertEqual(self.run_cli("send", alice["ref"], "--apply")[0], 0)
        bob = self.build(to=["bob@example.net"])
        self.assertNotEqual(alice["id"], bob["id"])
        self.assertEqual(self.run_cli("send", alice["ref"], "--apply")[0], 2)
        self.assertEqual([c["request"]["Destination"]["ToAddresses"] for c in self.calls], [["alice@example.net"]])
        self.assertEqual(send_module.ids(self.drafts), [bob["id"]])

    def test_an_edit_after_approval_is_not_sent_and_the_approved_one_is_refused(self):
        approved = self.build()
        self.body.write_text("$1000\n", encoding="utf-8")
        code, out, _ = self.run_cli("draft", approved["id"], *self.message_argv())
        self.assertEqual(code, 0)
        self.assertIn(f"send {approved['id']}/2 --apply", out)
        code, _, err = self.run_cli("send", approved["ref"], "--apply")
        self.assertEqual(code, 2)
        self.assertIn(f"edit 2 is newer; show draft {approved['id']}/2", err)
        self.assertEqual((self.calls, self.state(approved)), ([], "draft"))
        self.assertIn("Hello.", self.run_cli("draft", approved["ref"])[1])  # edit 1 is kept
        self.assertEqual(self.run_cli("send", f"{approved['id']}/2", "--apply")[0], 0)
        self.assertEqual(list(self.drafts.iterdir()), [])  # every edit went with it

    def test_apply_needs_the_edit(self):
        d = self.build()
        self.assertIn("--apply needs the edit too", self.run_cli("send", d["id"], "--apply")[2])
        self.assertEqual(self.calls, [])

    def test_only_a_whole_id_names_a_draft(self):
        d = self.build()
        for ref in ("1", d["id"][:8], d["id"].upper(), "..", f"../{self.drafts.name}", f"{d['id']}/", f"{d['id']}/0",
                    f"{d['id']}/01", f"{d['id']}/1/..", ""):
            for verb in (("draft",), ("send",), ("send", "--apply"), ("delete", "--apply"),
                         ("settle", "--not-sent", "--apply")):
                with self.subTest(ref=ref, verb=verb):
                    self.assertIn("names no draft", self.run_cli(verb[0], ref, *verb[1:])[2])
        self.assertEqual(send_module.ids(self.drafts), [d["id"]])

    def test_an_edit_never_writes_over_another(self):
        d = self.build()
        (self.drafts / d["id"] / "2.eml").write_bytes(b"cut off before its .json")
        self.assertEqual(send_module.draft(self.drafts, d["id"])["edit"], 1)
        self.assertEqual(self.build(draft_id=d["id"])["edit"], 3)
        self.assertEqual((self.drafts / d["id"] / "2.eml").read_bytes(), b"cut off before its .json")

    def test_a_draft_that_is_gone_or_sending_takes_no_edit(self):
        gone = self.build()
        self.run_cli("send", gone["ref"], "--apply")
        self.assertEqual(self.run_cli("draft", gone["id"], *self.message_argv())[0], 2)
        self.assertFalse((self.drafts / gone["id"]).exists())
        d = self.stuck()
        self.assertIn("marked 'sending'", self.run_cli("draft", d["id"], *self.message_argv())[2])
        self.assertEqual(send_module.edits(self.drafts, d["id"]), [1])


class Delete(SendCase):
    def test_delete_shows_then_removes_every_edit(self):
        d, other = self.build(), self.build()
        self.build(draft_id=d["id"])
        code, out, _ = self.run_cli("delete", d["id"])
        self.assertEqual(code, 1)
        self.assertIn("Dry run: nothing deleted.", out)
        self.assertEqual(len(send_module.ids(self.drafts)), 2)
        self.assertEqual(self.run_cli("delete", d["id"], "--apply")[0], 0)
        self.assertEqual([p.name for p in self.drafts.iterdir()], [other["id"]])
        self.assertEqual(self.run_cli("delete", d["id"], "--apply")[0], 2)

    def test_delete_takes_the_whole_draft_not_one_edit(self):
        d = self.build()
        self.assertIn("for the whole draft", self.run_cli("delete", d["ref"], "--apply")[2])
        self.assertEqual(send_module.ids(self.drafts), [d["id"]])

    def test_a_draft_that_may_have_gone_is_not_deleted(self):
        d = self.stuck()
        self.assertIn("marked 'sending'", self.run_cli("delete", d["id"], "--apply")[2])
        self.assertEqual(self.state(d), "sending")

    def test_what_a_crash_left_of_a_removed_draft_goes_at_the_next_removal(self):
        d = self.build()
        (self.drafts / f".{uuid.uuid7()}.gone").mkdir()
        self.assertEqual(len(json.loads(self.run_cli("draft", "--json")[1])["drafts"]), 1)
        self.run_cli("delete", d["id"], "--apply")
        self.assertEqual(list(self.drafts.iterdir()), [])


class Settle(SendCase):
    COPY = "<0100abc-000001@email.amazonses.com>"

    def test_not_sent_makes_it_a_draft_again(self):
        d = self.stuck()
        self.assertEqual(self.run_cli("settle", d["id"], "--not-sent")[0], 1)
        self.assertEqual(self.state(d), "sending")
        self.assertEqual(self.run_cli("settle", d["id"], "--not-sent", "--apply")[0], 0)
        self.assertEqual(self.state(d), "draft")
        self.assertEqual(self.run_cli("send", d["ref"], "--apply")[0], 0)

    def test_the_message_id_of_its_copy_records_it_and_removes_the_draft(self):
        d = self.stuck(subject="went")
        code, out, _ = self.run_cli("settle", d["id"], "--message-id", self.COPY)
        self.assertEqual(code, 1)
        self.assertIn("recorded as sent", out)
        self.assertFalse(self.sent.exists())
        self.assertEqual(self.run_cli("settle", d["id"], "--message-id", self.COPY.strip("<>"), "--apply")[0], 0)
        (line,) = send_module.sent_lines(self.sent)
        self.assertEqual((line["message_id"], line["ses_id"], line["draft"], line["subject"], line["to"]),
                         (self.COPY, "0100abc-000001", d["ref"], "went", ["bob@example.net"]))
        self.assertEqual(list(self.drafts.iterdir()), [])

    def test_a_crash_after_the_sent_log_was_written_settles_only_as_sent(self):
        d = self.build()
        with mock.patch.object(send_module, "_remove", side_effect=KeyboardInterrupt), \
                self.assertRaises(KeyboardInterrupt):
            self.run_cli("send", d["ref"], "--apply")
        (line,) = send_module.sent_lines(self.sent)
        code, _, err = self.run_cli("settle", d["id"], "--not-sent", "--apply")
        self.assertEqual(code, 2)
        self.assertIn(f"the sent log has it as {line['message_id']}", err)
        self.assertEqual(self.run_cli("settle", d["id"], "--message-id", line["message_id"], "--apply")[0], 0)
        self.assertEqual(send_module.sent_lines(self.sent), [line])
        self.assertEqual(list(self.drafts.iterdir()), [])

    def test_a_draft_that_is_not_sending_or_a_bad_message_id_is_refused(self):
        d = self.build()
        self.assertIn("nothing to settle", self.run_cli("settle", d["id"], "--not-sent", "--apply")[2])
        d = self.stuck()
        for bad in ("abc", "a b@example.net", "a@example.net\nX: 1", ""):
            with self.subTest(bad=bad):
                self.assertIn("not a Message-ID", self.run_cli("settle", d["id"], "--message-id", bad, "--apply")[2])
        self.assertFalse(self.sent.exists())


class DraftVerb(SendCase):
    def test_draft_builds_then_shows_the_destinations_and_never_sends(self):
        code, out, err = self.run_cli("draft", *self.message_argv())
        self.assertEqual((code, err), (0, ""))
        (draft_id,) = send_module.ids(self.drafts)
        self.assertIn(f"draft {draft_id}/1 (draft)", out)
        self.assertIn(f"send it with: python3.14 ~/.claude/skills/qux-mail/mail.py send {draft_id}/1 --apply", out)
        code, out, _ = self.run_cli("draft", draft_id)
        self.assertEqual(code, 0)
        self.assertIn("bcc:  owner@example.org", out)
        self.assertIn("profile ses-test, region us-east-1", out)
        self.assertEqual(self.calls, [])

    def test_draft_lists_drafts_and_sent_lines_newest_first(self):
        self.assertIn("no drafts and nothing sent", self.run_cli("draft")[1])
        self.build(subject="first")
        second = self.build(subject="second")
        self.sent.write_text(json.dumps({"message_id": "<old@x.example>", "sent_at": "t1", "subject": "s1",
                                         "to": ["bob@example.net"]}) + "\n"
                             + json.dumps({"message_id": "<new@x.example>", "sent_at": "t2", "subject": "s2",
                                           "to": ["bob@example.net"]}) + "\n", encoding="utf-8")
        code, out, _ = self.run_cli("draft", "--json")
        self.assertEqual(code, 0)
        result = json.loads(out)
        self.assertEqual(result["mode"], "list")
        self.assertEqual([d["subject"] for d in result["drafts"]], ["second", "first"])
        self.assertEqual([s["message_id"] for s in result["sent"]], ["<new@x.example>", "<old@x.example>"])
        text = self.run_cli("draft")[1].splitlines()
        self.assertTrue(text[0].startswith(f"draft {second['ref']}"))
        self.assertTrue(text[2].startswith("sent  t2  s2"))


class SendVerb(SendCase):
    def test_send_is_a_dry_run(self):
        d = self.build()
        for ref in (d["id"], d["ref"]):
            code, out, _ = self.run_cli("send", ref)
            self.assertEqual(code, 1)
            self.assertIn(f"draft {d['ref']} (draft)", out)
            self.assertIn("Dry run: nothing sent.", out)
        self.assertEqual(self.calls, [])
        self.assertFalse(self.sent.exists())

    def test_send_with_message_args_drafts_first_and_sends_nothing(self):
        code, out, _ = self.run_cli("send", *self.message_argv())
        self.assertEqual(code, 1)
        (draft_id,) = send_module.ids(self.drafts)
        self.assertIn(f"draft {draft_id}/1 (draft)", out)
        self.assertIn(f"send {draft_id}/1 --apply", out)
        self.assertEqual(self.calls, [])

    def test_send_of_a_draft_takes_no_message_args(self):
        d = self.build()
        code, _, err = self.run_cli("send", d["ref"], "--subject", "again")
        self.assertEqual(code, 2)
        self.assertIn(f"draft {d['id']} adds an edit", err)
        self.assertEqual(send_module.edits(self.drafts, d["id"]), [1])

    def test_apply_takes_only_a_draft(self):
        code, _, err = self.run_cli("send", *self.message_argv("--apply"))
        self.assertEqual(code, 2)
        self.assertIn("--apply needs ID/EDIT", err)
        self.assertFalse(self.drafts.exists())
        self.assertEqual(self.calls, [])

    def test_send_with_nothing_is_refused(self):
        code, _, err = self.run_cli("send")
        self.assertEqual(code, 2)
        self.assertIn("draft lists the drafts", err)


if __name__ == "__main__":
    unittest.main()
