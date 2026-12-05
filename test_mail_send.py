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
from unittest import mock

from test_mail import MailCase, send_module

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

    def message_argv(self, *extra):
        return ["--from", "desk@example.org", "--to", "bob@example.net", "--subject", "S",
                "--body", str(self.body), *extra]

    def store_eml(self, message_id, references):
        raw = (f"From: bob@example.net\r\nTo: desk@example.org\r\nMessage-ID: {message_id}\r\n"
               f"References: {references}\r\nSubject: hi\r\n\r\nbody\r\n").encode()
        folder = self.tmp / "mail" / "acct" / "messages" / "2026" / "10"
        folder.mkdir(parents=True)
        (folder / f"{send_module.mail_store.message_stem(raw)}.eml").write_bytes(raw)


def head_lines(d):
    return dict(line.split(": ", 1) for line in d["head"].splitlines())


class Build(SendCase):
    def test_build_writes_draft_1_private_with_bcc_only_in_destinations(self):
        d = self.build()
        head = head_lines(d)
        self.assertEqual((d["number"], d["state"]), (1, "draft"))
        self.assertEqual(d["bcc"], ["owner@example.org"])
        self.assertNotIn("Bcc", head)
        self.assertNotIn("Message-ID", head)
        self.assertEqual(head["Reply-To"], "owner@example.org")
        self.assertEqual((d["profile"], d["region"]), ("ses-test", "us-east-1"))
        self.assertEqual(d["text"], "Hello.\n")
        for path in (self.drafts / "1.eml", self.drafts / "1.json"):
            self.assertEqual(stat.S_IMODE(path.stat().st_mode), 0o600)
        for folder in (self.drafts, self.drafts.parent):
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
            raw = (self.drafts / f"{d['number']}.eml").read_bytes()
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

    def assertWillNotSend(self, starts, why):
        """Draft 1 holds a bad address: shown with the problem (exit 1), not sent (exit 2)."""
        code, out, _ = self.run_cli("draft", "1")
        self.assertEqual(code, 1)
        self.assertIn("draft 1 (draft)", out)
        self.assertIn(f"Will not send draft 1: {starts}", out)
        self.assertIn(why, out)
        self.assertEqual(self.run_cli("send", "1")[0], 2)
        self.refused(("send", "1", "--apply"), f"will not send draft 1: {starts}")
        self.assertEqual(json.loads((self.drafts / "1.json").read_text(encoding="utf-8"))["state"], "draft")
        self.assertEqual(self.calls, [])

    def test_a_saved_drafts_sidecar(self):
        meta_path = self.drafts / "1.json"
        for field, value, why in (("bcc", ["eve@example.net\r\nX: 1"], "holds a line break"),
                                  ("to", ["bob"], "not an address"), ("cc", None, "not an address"),
                                  ("from", "desk@example.org, eve@example.org", "more than one address")):
            self.build()
            meta = json.loads(meta_path.read_text(encoding="utf-8"))
            meta[field] = value
            meta_path.write_text(json.dumps(meta), encoding="utf-8")
            self.assertWillNotSend(f"draft 1 {meta_path}: {field} ", why)
            for path in (meta_path, self.drafts / "1.eml"):
                path.unlink()

    def test_a_saved_drafts_headers(self):
        eml_path = self.drafts / "1.eml"
        for old, new, header in ((b"To: Bob Baker <bob@example.net>", b"To: bob", "To"),
                                 (b"From: Mail Desk <desk@example.org>", b"From: desk", "From"),
                                 (b"Reply-To: owner@example.org", b"Reply-To: nobody", "Reply-To")):
            self.build()
            raw = eml_path.read_bytes()
            self.assertIn(old, raw)
            eml_path.write_bytes(raw.replace(old, new))
            self.assertWillNotSend(f"draft 1 {eml_path}: {header} ", "not an address")
            for path in (self.drafts / "1.json", eml_path):
                path.unlink()


    def test_good_addresses_from_every_source_still_send(self):
        self.with_defaults("bcc", "Archive <archive@{domain}>")
        d = self.build(to=['"Baker, Bob" <bob@example.net>'], cc=["Carol <carol@example.net>, dan@example.net"])
        self.assertEqual(d["bcc"], ["archive@example.org"])
        self.assertEqual(self.run_cli("send", "1")[0], 1)
        self.assertEqual(self.run_cli("send", "1", "--apply")[0], 0)
        self.assertEqual(self.calls[0]["request"]["Destination"]["BccAddresses"], ["archive@example.org"])


class BadSavedDraft(SendCase):
    """A saved draft with a bad address is listed, shown and fixable; only sending is refused."""

    def setUp(self):
        super().setUp()
        self.build(subject="good")
        self.build(subject="bad")
        self.meta_path = self.drafts / "2.json"
        meta = json.loads(self.meta_path.read_text(encoding="utf-8"))
        meta["bcc"] = ["eve@example.net\r\nX: 1"]
        self.meta_path.write_text(json.dumps(meta), encoding="utf-8")
        self.why = f"draft 2 {self.meta_path}: bcc 'eve@example.net\\r\\nX: 1': holds a line break"

    def test_the_list_shows_every_draft_and_marks_the_bad_one(self):
        code, out, err = self.run_cli("draft")
        self.assertEqual((code, err), (0, ""))
        lines = out.splitlines()
        self.assertTrue(lines[0].startswith("draft 2") and "bad" in lines[0], out)
        self.assertEqual(lines[1].strip(), f"will not send: {self.why}")
        self.assertTrue(lines[2].startswith("draft 1") and "good" in lines[2], out)
        result = json.loads(self.run_cli("draft", "--json")[1])
        self.assertEqual([d["problem"] for d in result["drafts"]], [self.why, None])

    def test_draft_n_shows_the_bad_draft_then_the_problem(self):
        code, out, err = self.run_cli("draft", "2")
        self.assertEqual((code, err), (1, ""))
        self.assertTrue(out.startswith("draft 2 (draft)"), out)
        self.assertIn("bcc:  eve@example.net\r\nX: 1", out)
        self.assertTrue(out.rstrip("\n").endswith(f"Will not send draft 2: {self.why}"), out)
        self.assertNotIn("send it with", out)
        self.assertEqual(self.run_cli("draft", "1")[0], 0)

    def test_send_n_shows_the_bad_draft_and_says_it_will_not_send(self):
        code, out, err = self.run_cli("send", "2")
        self.assertEqual((code, err), (2, ""))
        self.assertTrue(out.startswith("draft 2 (draft)"), out)
        self.assertTrue(out.rstrip("\n").endswith(f"Will not send draft 2: {self.why}"), out)
        self.assertNotIn("Dry run", out)
        self.assertEqual(self.run_cli("send", "1")[0], 1)

    def test_send_n_apply_refuses_the_bad_draft_and_nothing_reaches_ses(self):
        code, out, err = self.run_cli("send", "2", "--apply")
        self.assertEqual((code, out), (2, ""))
        self.assertEqual(err, f"refused: will not send draft 2: {self.why}\n")
        self.assertEqual(self.calls, [])
        self.assertEqual(json.loads(self.meta_path.read_text(encoding="utf-8"))["state"], "draft")
        self.assertFalse(self.sent.exists())

    def test_a_bad_draft_is_fixed_by_editing_it_or_drafting_again(self):
        self.assertEqual(self.build(subject="again")["number"], 3)
        meta = json.loads(self.meta_path.read_text(encoding="utf-8"))
        meta["bcc"] = ["eve@example.net"]
        self.meta_path.write_text(json.dumps(meta), encoding="utf-8")
        self.assertEqual(self.run_cli("send", "2")[0], 1)
        self.assertEqual(self.run_cli("send", "2", "--apply")[0], 0)
        self.assertEqual(self.calls[0]["request"]["Destination"]["BccAddresses"], ["eve@example.net"])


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
        self.build(cc=["carol@example.net"], attach=[attachment])
        raw = (self.drafts / "1.eml").read_bytes()
        code, out, err = self.run_cli("send", "1", "--apply")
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
        self.assertEqual(line["attachments"], ["a.pdf"])
        self.assertEqual(line["reply_to"], ["owner@example.org"])
        self.assertEqual(stat.S_IMODE(self.sent.stat().st_mode), 0o600)
        self.assertEqual(list(self.drafts.iterdir()), [])
        self.assertFalse((self.tmp / "mail").exists())

    def test_ses_failure_returns_the_draft_to_draft(self):
        self.build()
        self.ses["returncode"] = 254
        code, _, err = self.run_cli("send", "1", "--apply")
        self.assertEqual(code, 2)
        self.assertIn("SES refused draft 1 (aws exit 254): denied", err)
        self.assertEqual(json.loads((self.drafts / "1.json").read_text())["state"], "draft")
        self.assertFalse(self.sent.exists())
        self.assertEqual(sorted(p.name for p in self.drafts.iterdir()), ["1.eml", "1.json"])

    def test_no_message_id_leaves_the_draft_sending_so_it_cannot_go_twice(self):
        self.build()
        self.ses["stdout"] = "not json"
        self.assertEqual(self.run_cli("send", "1", "--apply")[0], 2)
        self.assertEqual(json.loads((self.drafts / "1.json").read_text())["state"], "sending")
        code, _, err = self.run_cli("send", "1", "--apply")
        self.assertEqual(code, 2)
        self.assertIn("marked 'sending'", err)
        self.assertEqual(len(self.calls), 1)

    def test_apply_refuses_a_missing_or_sending_draft(self):
        code, _, err = self.run_cli("send", "7", "--apply")
        self.assertEqual(code, 2)
        self.assertIn("no draft 7", err)
        self.build()
        meta_path = self.drafts / "1.json"
        meta = json.loads(meta_path.read_text())
        meta["state"] = "sending"
        meta_path.write_text(json.dumps(meta))
        code, _, err = self.run_cli("send", "1", "--apply")
        self.assertEqual(code, 2)
        self.assertIn("sending", err)
        self.assertEqual(self.calls, [])


class DraftVerb(SendCase):
    def test_draft_builds_then_shows_the_destinations_and_never_sends(self):
        code, out, err = self.run_cli("draft", *self.message_argv())
        self.assertEqual((code, err), (0, ""))
        self.assertIn("draft 1 (draft)", out)
        self.assertIn("send it with: python3.14 ~/.claude/skills/qux-mail/mail.py send 1 --apply", out)
        code, out, _ = self.run_cli("draft", "1")
        self.assertEqual(code, 0)
        self.assertIn("bcc:  owner@example.org", out)
        self.assertIn("profile ses-test, region us-east-1", out)
        self.assertEqual(self.calls, [])

    def test_draft_lists_drafts_and_sent_lines_newest_first(self):
        self.assertIn("no drafts and nothing sent", self.run_cli("draft")[1])
        self.build(subject="first")
        self.build(subject="second")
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
        self.assertTrue(text[0].startswith("draft 2"))
        self.assertTrue(text[2].startswith("sent  t2  s2"))

    def test_a_number_and_message_args_do_not_mix(self):
        self.build()
        for verb in ("draft", "send"):
            code, _, err = self.run_cli(verb, "1", "--subject", "again")
            self.assertEqual(code, 2, verb)
            self.assertIn("already built", err)
        self.assertEqual(send_module.numbers(self.drafts), [1])


class SendVerb(SendCase):
    def test_send_n_is_a_dry_run(self):
        self.build()
        code, out, _ = self.run_cli("send", "1")
        self.assertEqual(code, 1)
        self.assertIn("draft 1 (draft)", out)
        self.assertIn("Dry run: nothing sent.", out)
        self.assertEqual(self.calls, [])
        self.assertFalse(self.sent.exists())

    def test_send_with_message_args_drafts_first_and_sends_nothing(self):
        code, out, _ = self.run_cli("send", *self.message_argv())
        self.assertEqual(code, 1)
        self.assertIn("draft 1 (draft)", out)
        self.assertIn("send 1 --apply", out)
        self.assertEqual(send_module.numbers(self.drafts), [1])
        self.assertEqual(self.calls, [])

    def test_apply_takes_only_a_draft_number(self):
        code, _, err = self.run_cli("send", *self.message_argv("--apply"))
        self.assertEqual(code, 2)
        self.assertIn("--apply needs a draft number", err)
        self.assertFalse(self.drafts.exists())
        self.assertEqual(self.calls, [])

    def test_send_with_nothing_is_refused(self):
        code, _, err = self.run_cli("send")
        self.assertEqual(code, 2)
        self.assertIn("draft lists the drafts", err)


if __name__ == "__main__":
    unittest.main()
