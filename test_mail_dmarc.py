"""Tests for shared/skills/qux-mail's dmarc verb: finding DMARC reports by content,
reading them, and ranking threats, holes and statistics.
Run: python3 -m unittest test_mail_dmarc

Every domain, address and IP here is made up (example.org, documentation ranges).
"""

import gzip
import io
import re
import struct
import sys
import unittest
import zipfile
from datetime import date, datetime, timedelta, timezone
from email.message import EmailMessage
from unittest import mock

from test_mail import DEEP, MailCase, local_zone, stem

dmarc = sys.modules["mail_dmarc"]

TODAY = date(2026, 11, 3)
D = "example.org"


def stamp(day):
    return int(datetime.combine(day, datetime.min.time(), timezone.utc).timestamp())


def report_xml(*, records, domain=D, p="reject", sp="", pct="", org="rcv.example", rid="r1", day=TODAY, ns=False):
    """An aggregate report; each record is (ip, count, disposition, dkim, spf, signer)."""
    rows = "".join(
        f"<record><row><source_ip>{ip}</source_ip><count>{count}</count><policy_evaluated>"
        f"<disposition>{disp}</disposition><dkim>{dkim}</dkim><spf>{spf}</spf></policy_evaluated></row>"
        f"<identifiers><header_from>{domain}</header_from></identifiers>"
        f"<auth_results><dkim><domain>{signer}</domain><result>{dkim}</result></dkim>"
        f"<spf><domain>{signer}</domain><result>{spf}</result></spf></auth_results></record>"
        for ip, count, disp, dkim, spf, signer in records)
    xmlns = ' xmlns="urn:ietf:params:xml:ns:dmarc-2.0"' if ns else ""
    extra = (f"<sp>{sp}</sp>" if sp else "") + (f"<pct>{pct}</pct>" if pct else "")
    return (f'<?xml version="1.0"?><feedback{xmlns}><report_metadata><org_name>{org}</org_name>'
            f"<report_id>{rid}</report_id><date_range><begin>{stamp(day)}</begin>"
            f"<end>{stamp(day) + 86399}</end></date_range></report_metadata><policy_published>"
            f"<domain>{domain}</domain><adkim>r</adkim><aspf>r</aspf><p>{p}</p>{extra}"
            f"</policy_published>{rows}</feedback>").encode()


def zipped(xml):
    buf = io.BytesIO()
    with zipfile.ZipFile(buf, "w") as zf:
        zf.writestr("rcv.example!example.org!1!2.xml", xml)
    return buf.getvalue()


def zip_of(members, *, flag=0, method=None):
    """A stored zip of (name, bytes) members, its headers patched to set a general-purpose flag
    (1: encrypted) or a compression method (9: deflate64) that zipfile will not read."""
    buf = io.BytesIO()
    with zipfile.ZipFile(buf, "w") as zf:
        for name, data in members:
            zf.writestr(name, data)
    raw = bytearray(buf.getvalue())
    for sig, flag_at, method_at in ((b"PK\x03\x04", 6, 8), (b"PK\x01\x02", 8, 10)):
        i = raw.find(sig)
        while i >= 0:
            raw[i + flag_at] |= flag
            if method is not None:
                raw[i + method_at:i + method_at + 2] = struct.pack("<H", method)
            i = raw.find(sig, i + 4)
    return bytes(raw)


def message(subject, *, attach=None, ctype=("application", "gzip"), name="r.xml.gz", html=None):
    msg = EmailMessage()
    msg["From"] = "noreply-dmarc@rcv.example"
    msg["To"] = "dmarc@example.org"
    msg["Subject"] = subject
    msg["Date"] = "Tue, 03 Nov 2026 01:00:00 +0000"
    msg.set_content("report attached")
    if html:
        msg.add_alternative(html, subtype="html")
    if attach is not None:
        msg.add_attachment(attach, maintype=ctype[0], subtype=ctype[1], filename=name)
    return msg.as_bytes()


def failure_report(feedback_type="auth-failure"):
    """An RFC 6591 report: multipart/report holding a message/feedback-report part."""
    b = "b0undary"
    return (f"From: ruf@rcv.example\r\nTo: dmarc@example.org\r\n"
            f"Subject: DMARC failure report for example.org\r\nDate: Mon, 02 Nov 2026 10:00:00 +0000\r\n"
            f'MIME-Version: 1.0\r\nContent-Type: multipart/report; report-type=feedback-report; boundary="{b}"\r\n\r\n'
            f"--{b}\r\nContent-Type: text/plain\r\n\r\nfailed\r\n"
            f"--{b}\r\nContent-Type: message/feedback-report\r\n\r\n"
            f"Feedback-Type: {feedback_type}\r\nVersion: 1\r\nAuth-Failure: dmarc\r\n"
            f"Source-IP: 203.0.113.9\r\nReported-Domain: example.org\r\n"
            f"Arrival-Date: Mon, 02 Nov 2026 09:59:00 +0000\r\nDelivery-Result: reject\r\n\r\n"
            f"--{b}--\r\n").encode()


FASTMAIL = "phl-mx-01.messagingengine.com"  # the authserv-id Fastmail writes, as a real report carries


def signed_by(domain):
    """Fastmail's Authentication-Results for a message DKIM-signed by domain and by the forwarder."""
    return (f"Authentication-Results: {FASTMAIL}; dkim2=none (no signatures found); "
            f"dkim=pass (1024-bit rsa key sha256) header.d=forwardemail.net header.i=@forwardemail.net; "
            f"dkim=pass (2048-bit rsa key sha256) header.d={domain} header.i=@{domain}")


class DmarcCase(MailCase):
    def put(self, raw, *, account="dmarc@example.org", name="a", month="2026/11", auth=True):
        """Store a report as wicket would: given a Message-ID `<name@rcv.example>`, as a stored
        message carries, filed under messages/<month>/ by the stem of its bytes.

        `auth` is the receiver's header prepended above it: True for a DKIM pass by the From
        domain, False for none, or the header lines themselves."""
        eol = b"\r\n" if b"\r\n" in raw else b"\n"
        if auth is True:
            auth = signed_by(re.search(rb"^From:[^\n]*@([\w.-]+)", raw, re.M | re.I)[1].decode())
        if auth:
            raw = eol.join(line.encode() for line in auth.splitlines()) + eol + raw
        raw = b"Message-ID: <" + name.encode() + b"@rcv.example>" + eol + raw
        folder = self.root / account / "messages" / month
        folder.mkdir(parents=True, exist_ok=True)
        (folder / f"{stem(raw)}.eml").write_bytes(raw)

    def scan(self, **kwargs):
        return dmarc.dmarc(store=self.root, today=kwargs.pop("today", TODAY), **kwargs)


class FindingReports(DmarcCase):
    def setUp(self):
        super().setUp()
        self.root.mkdir()

    def test_a_zip_labelled_gzip_is_read_by_its_bytes(self):
        xml = report_xml(records=[("192.0.2.1", 3, "none", "pass", "pass", D)])
        self.put(message("Report domain: example.org Submitter: mimecast.org", attach=zipped(xml)))
        result = self.scan()
        self.assertEqual(result["stats"]["total"]["reports"], 1)
        self.assertEqual(result["stats"]["total"]["messages"], 3)
        self.assertEqual(result["unparseable"], 0)

    def test_an_html_body_naming_feedback_does_not_hide_the_gzip_beside_it(self):
        xml = report_xml(records=[("192.0.2.1", 2, "none", "pass", "pass", D)])
        self.put(message("[Preview] Report Domain: example.org", attach=gzip.compress(xml),
                         html="<div>Send feedback &nbsp; about this report</div>"))
        result = self.scan()
        self.assertEqual(result["stats"]["total"]["reports"], 1)
        self.assertEqual(result["unparseable"], 0)

    def test_bare_namespaced_xml_is_read(self):
        xml = report_xml(records=[("192.0.2.1", 1, "none", "pass", "pass", D)], ns=True)
        self.put(message("Report Domain: example.org", attach=xml, ctype=("text", "xml"), name="r.xml"))
        self.assertEqual(self.scan()["stats"]["total"]["reports"], 1)

    def test_a_report_stored_in_two_mailboxes_counts_once(self):
        raw = message("Report Domain: example.org", attach=gzip.compress(
            report_xml(records=[("192.0.2.1", 4, "none", "pass", "pass", D)])))
        self.put(raw, account="a@example.org")
        self.put(raw, account="b@example.org")
        result = self.scan()
        self.assertEqual(result["stats"]["total"]["messages"], 4)
        self.assertEqual(result["duplicates"], 1)

    def test_a_bad_attachment_is_counted_and_the_good_one_beside_it_read(self):
        msg = EmailMessage()
        msg["From"], msg["To"], msg["Subject"] = "r@rcv.example", "dmarc@example.org", "Report Domain: example.org"
        msg.set_content("two")
        msg.add_attachment(b"\x1f\x8bnot gzip", maintype="application", subtype="gzip", filename="bad.xml.gz")
        msg.add_attachment(gzip.compress(report_xml(records=[("192.0.2.1", 1, "none", "pass", "pass", D)])),
                           maintype="application", subtype="gzip", filename="good.xml.gz")
        self.put(msg.as_bytes())
        result = self.scan()
        self.assertEqual(result["unparseable"], 1)
        self.assertEqual(result["stats"]["total"]["reports"], 1)

    def test_a_report_past_the_size_cap_is_unparseable(self):
        self.put(message("Report Domain: example.org", attach=gzip.compress(
            report_xml(records=[("192.0.2.1", 1, "none", "pass", "pass", D)]))))
        with mock.patch.object(dmarc, "MAX_XML", 64):
            result = self.scan()
        self.assertEqual(result["unparseable"], 1)
        self.assertEqual(result["stats"]["total"]["reports"], 0)

    def test_a_zip_past_the_budget_across_members_or_the_member_limit_is_unparseable(self):
        one = report_xml(records=[("192.0.2.1", 1, "none", "pass", "pass", D)], rid="good")
        three = [(f"{i}.xml", report_xml(records=[("192.0.2.1", 1, "none", "pass", "pass", D)], rid=f"m{i}"))
                 for i in range(3)]  # each under the budget alone, past it together
        seventeen = [(f"{i}.xml", b"<a/>") for i in range(17)]  # one past the 16 allowed
        self.put(message("Report Domain: example.org", attach=gzip.compress(one)), name="good")
        self.put(message("Report Domain: example.org", attach=zip_of(three), name="r.zip"), name="big")
        self.put(message("Report Domain: example.org", attach=zip_of(seventeen), name="r.zip"), name="many")
        with mock.patch.object(dmarc, "MAX_XML", 2 * len(three[0][1]) + len(three[0][1]) // 2):
            result = self.scan()
        self.assertEqual(result["unparseable"], 2)
        self.assertEqual(result["stats"]["total"]["reports"], 1)

    def test_an_encrypted_or_deflate64_zip_member_is_unparseable_not_fatal(self):
        xml = report_xml(records=[("192.0.2.1", 1, "none", "pass", "pass", D)])
        self.put(message("Report Domain: example.org", attach=gzip.compress(xml)), name="good")
        self.put(message("Report Domain: example.org", attach=zip_of([("r.xml", xml)], flag=1), name="r.zip"),
                 name="encrypted")
        self.put(message("Report Domain: example.org", attach=zip_of([("r.xml", xml)], method=9), name="r.zip"),
                 name="deflate64")
        result = self.scan()
        self.assertEqual(result["unparseable"], 2)
        self.assertEqual(result["stats"]["total"]["reports"], 1)

    def test_a_date_past_9999_in_utc_has_no_day_and_does_not_end_the_run(self):
        raw = message("Weekly DMARC Report").replace(
            b"Date: Tue, 03 Nov 2026 01:00:00 +0000", b"Date: Fri, 31 Dec 9999 23:00:00 -1200", 1)
        self.put(raw)
        rows = self.scan()["other_dmarc_mail"]
        self.assertEqual([(r["subject"], r["date"]) for r in rows], [("Weekly DMARC Report", "")])

    def test_landmarc_in_the_subject_of_mail_to_dmarc_is_not_dmarc_mail(self):
        msg = EmailMessage()
        msg["From"], msg["To"] = "friend@example.net", "dmarc@example.org"
        msg["Subject"] = "Brunch at Landmarc"
        msg.set_content("see you")
        self.put(msg.as_bytes())
        result = self.scan()
        self.assertEqual(result["candidates"], 1)
        self.assertEqual(result["other_dmarc_mail"], [])

    def test_a_forged_report_is_skipped_and_counted_by_its_sender(self):
        def report(sender, rid):
            raw = message("Report Domain: example.org", attach=gzip.compress(
                report_xml(records=[("192.0.2.1", 1, "none", "pass", "pass", D)], rid=rid)))
            return raw.replace(b"From: noreply-dmarc@rcv.example", b"From: " + sender.encode(), 1)

        self.put(report("noreply-dmarc@rcv.example", "good"), name="good")
        forged = {
            "no-header@rcv1.example": False,
            "untrusted@rcv2.example": "Authentication-Results: mx.attacker.example; dkim=pass header.d=rcv2.example",
            "forwarder@google.com": (f"Authentication-Results: {FASTMAIL}; "
                                     "dkim=pass header.d=forwardemail.net header.i=@forwardemail.net"),
            "failed@rcv4.example": f"Authentication-Results: {FASTMAIL}; dkim=fail header.d=rcv4.example",
            "noreply@rcv5.example": f"Authentication-Results: {FASTMAIL}; dkim=pass header.d=cv5.example",
            "arc@rcv6.example": (f"Authentication-Results: {FASTMAIL}; arc=pass; "
                                 "x-arc-dkim=pass header.i=@rcv6.example; dkim2=pass header.d=rcv6.example"),
        }
        for sender, auth in forged.items():
            self.put(report(sender, sender), name=sender.partition("@")[0], auth=auth)
        # the sender's own header, below the receiver's Received line, claiming a pass
        lower = report("below@rcv7.example", "below").replace(
            b"From: below@rcv7.example",
            b"From: below@rcv7.example\nAuthentication-Results: " + FASTMAIL.encode()
            + b"; dkim=pass header.d=rcv7.example", 1)
        self.put(lower, name="below", auth=(f"Authentication-Results: {FASTMAIL}; dkim=none\n"
                                            f"Received: from mx1.forwardemail.net by {FASTMAIL}"))
        # a mailbox on an unlisted host: nothing below its receiver's header is believed
        elsewhere = report("elsewhere@rcv8.example", "elsewhere").replace(
            b"From: elsewhere@rcv8.example",
            b"From: elsewhere@rcv8.example\nAuthentication-Results: " + FASTMAIL.encode()
            + b"; dkim=pass header.d=rcv8.example", 1)
        self.put(elsewhere, name="elsewhere", auth="Authentication-Results: mx.other.example; dkim=none")
        result = self.scan()
        self.assertEqual(result["stats"]["total"]["reports"], 1)
        self.assertEqual(result["unauthenticated"], 8)
        self.assertEqual(sorted(u["from"] for u in result["stats"]["unauthenticated"]),
                         sorted([*forged, "below@rcv7.example", "elsewhere@rcv8.example"]))

    def test_a_correctly_signed_report_is_reviewed(self):
        def report(sender, rid):
            raw = message("Report Domain: example.org", attach=gzip.compress(
                report_xml(records=[("192.0.2.1", 1, "none", "pass", "pass", D)], rid=rid)))
            return raw.replace(b"From: noreply-dmarc@rcv.example", b"From: " + sender.encode(), 1)

        signed = {
            "noreply-dmarc@rcv.example": signed_by("rcv.example"),  # forwarder first, reporter later
            "noreply-dmarc-support@google.com": ("Authentication-Results: mx.google.com; "
                                                 "dkim=pass header.i=@google.com header.s=20230601"),
            "dmarcreport@microsoft.com": signed_by("notification.microsoft.com"),
            "reports@mail.rcv8.example": signed_by("rcv8.example"),
            "split@rcv9.example": (f"Authentication-Results: {FASTMAIL}; x-ptr=pass\n"
                                   f"Authentication-Results: {FASTMAIL}; bimi=none\n"
                                   f"Authentication-Results: {FASTMAIL}; dkim=pass header.d=rcv9.example"),
        }
        for sender, auth in signed.items():
            self.put(report(sender, sender), name=sender.partition("@")[0], auth=auth)
        result = self.scan()
        self.assertEqual(result["stats"]["total"]["reports"], len(signed))
        self.assertEqual(result["unauthenticated"], 0)

    def test_a_forged_pass_does_not_downgrade_a_threat(self):
        spoofer = "198.51.100.7"
        self.put(message("Report Domain: example.org", attach=gzip.compress(report_xml(
            records=[(spoofer, 5, "none", "fail", "fail", "attacker.example")], rid="real"))), name="real")
        self.put(message("Report Domain: example.org", attach=gzip.compress(report_xml(
            records=[(spoofer, 1, "none", "pass", "pass", D)], rid="forged"))), name="forged", auth=False)
        threat = [t for t in self.scan()["threats"] if t["source_ip"] == spoofer]
        self.assertEqual([(t["severity"], t["pass_claimed_by"]) for t in threat], [("high", [])])

    def test_signed_passes_never_lower_a_delivered_threat_and_name_who_signed_them(self):
        spoofer = "198.51.100.7"
        self.put(message("Report Domain: example.org", attach=gzip.compress(report_xml(
            day=date.today(), records=[(spoofer, 5, "none", "fail", "fail", "attacker.example")], rid="real"))),
            name="real")
        for n, sender in enumerate(("attacker.example", "second.example", "attacker.example")):
            raw = message("Report Domain: example.org", attach=gzip.compress(report_xml(
                day=date.today(), org="google.com", rid=f"claim{n}",  # the name inside is the sender's to write
                records=[(spoofer, 900, "none", "pass", "pass", D)])))
            self.put(raw.replace(b"@rcv.example", b"@" + sender.encode(), 1), name=f"claim{n}")
        result = self.scan(today=date.today())
        self.assertEqual(result["stats"]["total"]["reports"], 4)
        self.assertEqual([(t["source_ip"], t["severity"], t["pass_claimed_by"]) for t in result["threats"]],
                         [(spoofer, "high", ["attacker.example", "second.example"])])
        code, out, _ = self.run_cli("dmarc")
        self.assertEqual(code, 1, out)
        row = next(line for line in out.splitlines() if spoofer in line)
        self.assertTrue(row.startswith("high"), row)
        self.assertIn("attacker.example, second.example", row)

    def test_a_signed_report_cannot_cancel_or_replace_another_reporters_failures(self):
        spoofer = "198.51.100.7"

        def put(name, sender, count, disposition, rid):
            raw = message("Report Domain: example.org", attach=gzip.compress(report_xml(
                records=[(spoofer, count, disposition, "fail", "fail", "x.example")], rid=rid)))
            self.put(raw.replace(b"@rcv.example", b"@" + sender.encode(), 1), name=name, month=months[name])

        # the walk meets one of the two copies first, whichever order it takes
        months = {"before": "2026/10", "real": "2026/11", "after": "2026/12", "negative": "2026/11"}
        put("real", "rcv.example", 5, "none", "r1")
        put("before", "attacker.example", 1, "reject", "r1")
        put("after", "second.example", 1, "reject", "r1")
        put("negative", "attacker.example", -5, "none", "r2")
        result = self.scan()
        self.assertEqual([(t["source_ip"], t["severity"], t["delivered"]) for t in result["threats"]],
                         [(spoofer, "high", 5)])
        self.assertEqual((result["duplicates"], result["unparseable"]), (0, 1))

    def test_a_report_sent_to_dmarc_is_read_whatever_its_subject_and_sender(self):
        msg = EmailMessage()
        msg["From"], msg["To"] = "postmaster@rcv.example", "DMARC <dmarc@example.net>"
        msg["Subject"] = "=?iso-2022-jp?B?GyRCJUklYSUkJXMbKEI=?="  # a subject naming nothing
        msg.set_content("attached")
        msg.add_attachment(gzip.compress(report_xml(records=[("192.0.2.1", 1, "none", "pass", "pass", D)])),
                           maintype="application", subtype="gzip", filename="r.xml.gz")
        self.put(msg.as_bytes())
        result = self.scan()
        self.assertEqual((result["candidates"], result["stats"]["total"]["reports"]), (1, 1))

    def test_a_report_sent_to_a_dmarc_plus_tag_address_is_read(self):
        for to in ("dmarc+gfinfra@example.org", "DMARC+Ops_2@example.net"):
            with self.subTest(to=to):
                raw = message("Report Domain: example.org", attach=gzip.compress(
                    report_xml(records=[("192.0.2.1", 1, "none", "pass", "pass", D)], rid=to)))
                raw = raw.replace(b"To: dmarc@example.org", b"To: " + to.encode(), 1)
                self.put(raw, name=to.partition("@")[0])
        result = self.scan()
        self.assertEqual((result["candidates"], result["stats"]["total"]["reports"]), (2, 2))

    def test_a_report_sent_to_another_address_is_not_read(self):
        for to in ("security@example.org", "admin@dmarc.example.org", "notdmarc@example.org",
                   "dmarc+@example.org", "dmarcx+a@example.org", "notdmarc+a@example.org",
                   "dmarc+a.b@example.org"):
            with self.subTest(to=to):
                raw = message("Report Domain: example.org", attach=gzip.compress(
                    report_xml(records=[("192.0.2.1", 1, "none", "pass", "pass", D)])))
                raw = raw.replace(b"To: dmarc@example.org", b"To: " + to.encode(), 1)
                self.put(raw, name=to.partition("@")[0])
        result = self.scan()
        self.assertEqual((result["candidates"], result["stats"]["total"]["reports"]), (0, 0))

    def test_mail_naming_dmarc_with_no_report_is_listed_for_the_owner(self):
        self.put(message("Weekly DMARC Report: Action Required"))
        rows = self.scan()["other_dmarc_mail"]
        self.assertEqual([r["subject"] for r in rows], ["Weekly DMARC Report: Action Required"])

    def test_a_failure_report_is_read_and_an_abuse_report_is_not(self):
        self.put(failure_report(), name="ruf")
        self.put(failure_report("abuse"), name="abuse")
        rows = self.scan()["failure_reports"]
        self.assertEqual(len(rows), 1)
        self.assertEqual((rows[0]["source_ip"], rows[0]["domain"], rows[0]["auth_failure"], rows[0]["date"]),
                         ("203.0.113.9", D, "dmarc", "2026-11-02"))
        self.assertTrue(rows[0]["recent"])


class Ranking(DmarcCase):
    def setUp(self):
        super().setUp()
        self.root.mkdir()

    def add(self, name, **kwargs):
        month = kwargs.get("day", TODAY).strftime("%Y/%m")  # the store files a report by when it came
        self.put(message(f"Report Domain: {kwargs.get('domain', D)}",
                         attach=gzip.compress(report_xml(rid=name, **kwargs))), name=name, month=month)

    def test_threats_rank_recent_then_delivered_then_claimed_and_blocked_go_to_stats(self):
        old = TODAY - timedelta(days=200)
        self.add("legit", records=[("192.0.2.1", 5, "none", "pass", "pass", D),
                                   ("192.0.2.1", 1, "reject", "fail", "fail", D)])
        self.add("blocked", records=[("198.51.100.7", 2, "reject", "fail", "fail", "spoof.example")])
        self.add("delivered", p="none", records=[("203.0.113.5", 3, "none", "fail", "fail", "spoof.example")])
        self.add("old", day=old, p="none", records=[("203.0.113.99", 9, "none", "fail", "fail", "spoof.example")])
        self.add("quarantined", records=[("198.51.100.8", 1, "quarantine", "fail", "fail", "spoof.example")])
        result = self.scan()
        self.assertEqual([(t["source_ip"], t["severity"], t["recent"]) for t in result["threats"]],
                         [("203.0.113.5", "high", True), ("192.0.2.1", "low", True),
                          ("203.0.113.99", "high", False)])
        self.assertEqual(result["stats"]["blocked"],
                         [{"domain": D, "sources": 2, "messages": 3, "quarantined": 1, "rejected": 2,
                           "first": result["stats"]["blocked"][0]["first"],
                           "last": result["stats"]["blocked"][0]["last"]}])

    def test_holes_name_a_weak_policy_and_a_sender_passing_on_spf_alone(self):
        self.add("none", records=[("192.0.2.1", 1, "none", "pass", "pass", D)], p="none")
        self.add("pct", domain="pct.example", p="quarantine", pct="50",
                 records=[("192.0.2.2", 1, "none", "pass", "pass", "pct.example")])
        self.add("sp", domain="sp.example", p="reject", sp="none",
                 records=[("192.0.2.3", 1, "none", "pass", "pass", "sp.example")])
        self.add("spf", domain="spf.example", p="reject",
                 records=[("192.0.2.4", 3, "none", "fail", "pass", "mailer.example")])
        self.add("quiet", domain="quiet.example", p="reject", day=TODAY - timedelta(days=90),
                 records=[("192.0.2.5", 1, "none", "pass", "pass", "quiet.example")])
        holes = [(h["severity"], h["domain"], h["kind"]) for h in self.scan()["holes"]]
        self.assertEqual(holes, [("high", D, "p=none"),
                                 ("medium", "pct.example", "pct=50"),
                                 ("medium", "sp.example", "sp=none"),
                                 ("medium", "spf.example", "DKIM not aligned"),
                                 ("low", "quiet.example", "no recent reports")])

    def test_the_published_policy_is_what_most_reporters_say_not_the_newest_report(self):
        ok = [("192.0.2.1", 1, "none", "pass", "pass", D)]
        for org in ("a.example", "b.example"):
            self.add(org, org=org, sp="reject", day=TODAY - timedelta(days=1), records=ok)
        self.add("odd", org="odd.example", sp="none", records=ok)  # the newest report, and the only sp=none
        self.assertEqual(self.scan()["holes"], [])

    def test_a_policy_hole_most_reporters_show_is_reported_with_their_count(self):
        ok = [("192.0.2.1", 1, "none", "pass", "pass", D)]
        for org in ("a.example", "b.example"):
            self.add(org, org=org, sp="none", day=TODAY - timedelta(days=1), records=ok)
        self.add("odd", org="odd.example", sp="reject", records=ok)
        holes = self.scan()["holes"]
        self.assertEqual([h["kind"] for h in holes], ["sp=none"])
        self.assertIn(f"as published on {TODAY.isoformat()}, per 2 of 3 reporters", holes[0]["detail"])

    def test_a_policy_hole_on_a_report_past_the_quiet_window_is_not_reported(self):
        self.add("stale", p="none", day=TODAY - timedelta(days=90),
                 records=[("192.0.2.1", 1, "none", "pass", "pass", D)])
        result = self.scan()
        self.assertEqual([(h["severity"], h["kind"]) for h in result["holes"]], [("low", "no recent reports")])
        self.assertFalse(dmarc.alarming(result))

    def test_a_sender_last_on_spf_alone_past_the_quiet_window_is_not_a_hole(self):
        self.add("old", day=TODAY - timedelta(days=90), records=[("192.0.2.1", 3, "none", "fail", "pass", "old.example")])
        self.add("now", records=[("192.0.2.2", 1, "none", "pass", "pass", D)])
        self.assertEqual(self.scan()["holes"], [])

    def test_a_sender_whose_newest_mail_passed_dkim_is_not_a_hole(self):
        self.add("before", day=TODAY - timedelta(days=20), records=[("192.0.2.1", 3, "none", "fail", "pass", D)])
        self.add("after", day=TODAY - timedelta(days=5), records=[("192.0.2.1", 2, "none", "pass", "pass", D)])
        self.assertEqual(self.scan()["holes"], [])

    def test_a_kept_spf_hole_is_dated_by_its_last_spf_only_message(self):
        spf_day = TODAY - timedelta(days=5)
        self.add("signed", day=TODAY - timedelta(days=20), records=[("192.0.2.1", 2, "none", "pass", "pass", D)])
        self.add("unsigned", day=spf_day, records=[("192.0.2.1", 3, "none", "fail", "pass", D)])
        holes = self.scan()["holes"]
        self.assertEqual([h["kind"] for h in holes], ["DKIM not aligned"])
        self.assertIn(f"3 of 5 passing messages passed on SPF alone (last {spf_day.isoformat()})", holes[0]["detail"])

    def test_statistics_count_by_domain_reporter_and_month(self):
        self.add("a", records=[("192.0.2.1", 4, "none", "pass", "pass", D),
                               ("198.51.100.7", 1, "reject", "fail", "fail", "spoof.example")])
        self.add("b", org="other.example", day=TODAY - timedelta(days=40),
                 records=[("192.0.2.1", 2, "none", "pass", "pass", D)])
        stats = self.scan()["stats"]
        self.assertEqual(stats["total"]["messages"], 7)
        self.assertEqual(stats["total"]["failing"], 1)
        self.assertEqual([(d["domain"], d["reports"], d["messages"], d["failing"], d["p"]) for d in stats["domains"]],
                         [(D, 2, 7, 1, "reject")])
        self.assertEqual([r["reporter"] for r in stats["reporters"]], ["other.example", "rcv.example"])
        self.assertEqual([m["month"] for m in stats["months"]], ["2026-09", "2026-11"])

    def test_domain_and_date_filters(self):
        self.add("a", records=[("192.0.2.1", 1, "none", "pass", "pass", D)])
        self.add("b", domain="other.example", records=[("192.0.2.2", 1, "none", "pass", "pass", "other.example")])
        self.add("c", day=date(2026, 1, 5), records=[("192.0.2.3", 1, "none", "pass", "pass", D)])
        self.assertEqual(self.scan(domain=["other.example"])["stats"]["total"]["reports"], 1)
        self.assertEqual(self.scan(after="2026-02-01")["stats"]["total"]["reports"], 2)
        self.assertEqual(self.scan(before="2026-02-01")["stats"]["total"]["reports"], 1)


class ReportDay(unittest.TestCase):
    """_day is the UTC day; a "-0000" date is UTC (RFC 5322 3.3), not this machine's local time."""

    MINUS = "Mon, 01 Jun 2026 02:00:00 -0000"

    def test_a_minus_0000_date_and_arrival_date_are_read_as_utc(self):
        msg = EmailMessage()
        msg["Date"] = self.MINUS
        with local_zone("Asia/Kolkata"):  # 02:00 read as IST would be 31 May in UTC
            self.assertEqual(dmarc._day(msg), "2026-06-01")  # pylint: disable=protected-access
            self.assertEqual(dmarc._day(EmailMessage(), self.MINUS), "2026-06-01")  # pylint: disable=protected-access

    def test_an_unreadable_date_is_still_the_empty_day(self):
        msg = EmailMessage()
        msg["Date"] = "not a date"
        self.assertEqual(dmarc._day(msg, "nor this"), "")  # pylint: disable=protected-access
        self.assertEqual(dmarc._day(EmailMessage()), "")  # pylint: disable=protected-access


class DmarcCommandLine(DmarcCase):
    def test_exit_1_on_a_recent_delivered_threat_and_0_on_a_blocked_one(self):
        self.root.mkdir()
        today = date.today()
        self.put(message("Report Domain: example.org", attach=gzip.compress(
            report_xml(day=today, records=[("192.0.2.1", 1, "none", "pass", "pass", D)]))), name="ok")
        code, out, _ = self.run_cli("dmarc")
        self.assertEqual(code, 0, out)
        self.assertIn("THREATS", out)
        self.put(message("Report Domain: example.org", attach=gzip.compress(
            report_xml(rid="r2", day=today, records=[("198.51.100.7", 1, "reject", "fail", "fail", "x.example")]))),
            name="blocked")
        code, out, _ = self.run_cli("dmarc")
        self.assertEqual(code, 0, out)
        self.assertNotIn("198.51.100.7", out)  # counted per domain under BLOCKED, not listed as a threat
        self.assertGreater(out.index("BLOCKED"), out.index("HOLES"))
        self.put(message("Report Domain: example.org", attach=gzip.compress(
            report_xml(rid="r3", day=today, p="none", records=[("198.51.100.9", 1, "none", "fail", "fail", "x.example")]))),
            name="delivered")
        code, out, _ = self.run_cli("dmarc")
        self.assertEqual(code, 1)
        self.assertLess(out.index("198.51.100.9"), out.index("BY DOMAIN"))

    def test_a_message_that_raises_is_skipped_named_and_logged(self):
        self.root.mkdir()
        today = date.today()
        self.put(message("Report Domain: example.org", attach=gzip.compress(report_xml(
            rid="good", day=today, p="none", records=[("198.51.100.9", 1, "none", "fail", "fail", "x.example")]))),
            name="good")
        junk = message("Report Domain: example.org", attach=gzip.compress(report_xml(
            rid="junk", day=today, records=[("192.0.2.1", 1, "none", "pass", "pass", D)])))
        self.put(junk.replace(b"To: dmarc@", f"To: {DEEP} dmarc@".encode(), 1), name="junk-to")
        self.put(junk.replace(b"From: ", f"From: {DEEP} ".encode(), 1), name="junk-from")
        code, out, err = self.run_cli("dmarc")
        self.assertEqual(code, 1, err)  # the good report's delivered threat
        self.assertIn("198.51.100.9", out)
        self.assertIn("UNREADABLE: skipped, so any report in them is missing above", out)
        self.assertEqual(out.count("RecursionError: maximum recursion depth exceeded"), 2)
        self.assertEqual(len(self.logged("dmarc.file")), 2)

    def test_refuses_without_a_store(self):
        with mock.patch.dict("os.environ", {"ENINE_MAIL_STORE": ""}):
            code, _, err = self.run_cli("dmarc")
        self.assertEqual(code, 2)
        self.assertIn("ENINE_MAIL_STORE", err)

    def test_json(self):
        self.root.mkdir()
        code, out, _ = self.run_cli("dmarc", "--json")
        self.assertEqual(code, 0)
        self.assertIn('"threats": []', out)


if __name__ == "__main__":
    unittest.main()
