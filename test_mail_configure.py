"""Tests for `mail.py configure` (shared/skills/qux-mail/mail_configure.py and the service code
beside it): the standard checks, the report and Forward Email.
Fastmail's are in test_mail_configure_fastmail. Run: python3 -m unittest test_mail_configure

Lives at the repo root for the reason test_git_boundary.py gives: a top-level file is never
installed.

Every test runs against in-memory Forward Email and Porkbun fakes (FakeApis replaces the
one HTTP function, in qux-dns's api_client.py) and never touches the network or the real credentials
files. The zone file is written in the format of helpers/get-zone-file.js in forwardemail.net.
Expected records are written out here, never read from the code under test. test_porkbun,
test_configure_domain_eninesites and the other tests import FakeApis, Run and load() from here.
"""

import argparse
import ast
import contextlib
import http.server
import importlib.util
import io
import sys
import tempfile
import threading
import unittest
from pathlib import Path

SKILLS = Path(__file__).resolve().parent / "shared" / "skills"


def load(name, filename):
    """Import a skill script by path, as the skill runs it.

    Registered in sys.modules, so a script that imports it by name (`import porkbun_client`) gets
    this same module and the fakes patched into it.
    """
    spec = importlib.util.spec_from_file_location(filename[:-3], SKILLS / name / filename)
    module = importlib.util.module_from_spec(spec)
    sys.modules[spec.name] = module
    spec.loader.exec_module(module)
    return module


NEUTRAL = (SKILLS / "qux-dns").is_dir()
ac = load("qux-dns", "api_client.py") if NEUTRAL else None  # one http for both APIs
dr = load("qux-dns", "dns_records.py") if NEUTRAL else None  # before the scripts, which import both by name
pc = load("qux-porkbun", "porkbun_client.py")
fc = load("qux-forwardemail", "forwardemail_client.py")
mail = load("qux-mail", "mail.py")
md = sys.modules.get("mail_dns")
# A tree before qux-dns held all three in porkbun_client: there its tests fail one by one.
ac, dr, md = ac or pc, dr or pc, md or pc
mf = sys.modules.get("mail_forwardemail")  # get: on a tree without it, its tests fail one by one
D = "example.com"
DKIM = "v=DKIM1; k=rsa; p=" + "A" * 392 + ";"
FE_API = "https://api.forwardemail.net/v1"
FE_DMARC = "v=DMARC1; p=reject; pct=100; rua=mailto:dmarc-abc@forwardemail.net;"
CANON = f"v=DMARC1; p=reject; pct=100; rua=mailto:dmarc@{D}"  # gantry's canon DMARC for D


def quoted(value):
    """TXT data as get-zone-file.js writes it: quoted 255-character strings."""
    return " ".join('"%s"' % value[i:i + 255] for i in range(0, len(value), 255))


def zone_file(dmarc=FE_DMARC):
    return f"""; DNS records for {D} from Forward Email (https://forwardemail.net)
; Existing MX records for this name must be removed.
{D}.  3600 IN MX    0 mx1.forwardemail.net.
{D}.  3600 IN MX    0 mx2.forwardemail.net.
{D}.  3600 IN TXT   {quoted('forward-email-site-verification=AbCdEf1234')}

; SPF: a name has one SPF record, so if you already have one, add include:spf.forwardemail.net to it instead
{D}.  3600 IN TXT   {quoted('v=spf1 include:spf.forwardemail.net -all')}

; DKIM
fe-a1b2c3._domainkey.{D}.  3600 IN TXT   {quoted(DKIM)}
fe-bounces.{D}.  3600 IN CNAME forwardemail.net.
_dmarc.{D}.  3600 IN TXT   {quoted(dmarc)}
autoconfig.{D}.  3600 IN CNAME autoconfig.forwardemail.net.
_submission._tcp.{D}.  3600 IN SRV   5 1 587 smtp.forwardemail.net.
"""


ZONE = zone_file()
WANTED = 9


def porkbun_new_domain():
    """What Porkbun holds for a newly registered domain, plus its forwarding mail records."""
    return [
        {"name": "", "type": "ALIAS", "content": "pixie.porkbun.com"},
        {"name": "*", "type": "CNAME", "content": "pixie.porkbun.com"},
        {"name": "", "type": "NS", "content": "curitiba.porkbun.com"},
        {"name": "", "type": "NS", "content": "salvador.porkbun.com"},
        {"name": "", "type": "MX", "content": "fwd1.porkbun.com", "prio": 10},
        {"name": "", "type": "MX", "content": "fwd2.porkbun.com", "prio": 20},
        {"name": "", "type": "TXT", "content": "v=spf1 include:_spf.porkbun.com ~all"},
        {"name": "", "type": "TXT", "content": "google-site-verification=keepme"},
        {"name": "_dmarc", "type": "TXT", "content": "v=DMARC1; p=none"},
    ]


def another_mail_host():
    """A new domain whose apex MX point at a mail host of the owner's, not at Porkbun's forwarding."""
    zone = [r for r in porkbun_new_domain() if r["type"] != "MX"]
    return zone + [{"name": "", "type": "MX", "content": "mx.example.net", "prio": 10}]


class FakeApis:
    """Forward Email and Porkbun, enough of each for the scripts; `writes` logs every write,
    `fe_calls` every Forward Email call. Porkbun's account holds the domains in `held`. The
    domain is on Forward Email's `plan`; verify-records answers `verified` when given, else
    whether mx1.forwardemail.net is an apex MX."""

    def __init__(self, records, fe_exists=False, api_access=True, zone=ZONE, held=(D,), plan="team",
                 verified=None, blockers=()):
        self.records = {str(i): dict(r) for i, r in enumerate(records, 100)}
        self.next_id = 500
        self.plan = plan
        self.verified = verified
        self.blockers = list(blockers)  # preflight blockers of the zone itself, such as dnssec-active
        self.fe_exists = fe_exists
        self.api_access = api_access
        self.zone = zone
        self.held = held
        self.writes = []
        self.fe_calls = []
        self.rehearsals = []  # creates sent with dryRun, which write nothing
        self.keys = set()  # every Porkbun API key a call carried

    def find(self, rtype, name=""):
        return sorted(r["content"] for r in self.records.values() if r["type"] == rtype and r["name"] == name)

    def http(self, method, url, headers, body=None):
        if url.startswith(FE_API):
            self.fe_calls.append((method, url[len(FE_API):]))
            return self.forward_email(method, url[len(FE_API):], body)
        parts = url[len(pc.PB_API):].strip("/").split("/")
        self.keys.add(headers["X-API-Key"])
        if parts == ["domain", "listAll"]:
            return 200, {"status": "SUCCESS", "domains": [{"domain": d} for d in self.held if d == body["domain"]]}
        if not self.api_access:
            return 400, {"status": "ERROR", "code": "API_ACCESS_DISABLED", "message": "not opted in"}
        if method == "POST":
            assert body["apikey"] and body["secretapikey"]
        if parts[:2] == ["dns", "retrieve"]:
            return 200, {"status": "SUCCESS", "records": [self.as_porkbun(i, r) for i, r in self.records.items()]}
        if parts[:2] == ["dns", "preflight"]:
            spf = [c for c in self.find("TXT") if c.startswith("v=spf1")]
            return 200, {"status": "SUCCESS", "warnings": [],
                         "blockers": self.blockers + (["spf-duplicate"] if len(spf) > 1 else [])}
        if parts[:2] == ["dns", "create"] and body.get("dryRun"):
            self.rehearsals.append((body["name"], body["type"], body["content"]))
            return 200, {"status": "SUCCESS", "dryRun": True, "wouldSucceed": True}
        if parts[:2] == ["dns", "create"]:
            self.writes.append(("create", body["name"], body["type"], body["content"]))
            self.records[str(self.next_id)] = self.from_body(body)
            self.next_id += 1
            return 200, {"status": "SUCCESS", "id": self.next_id - 1}
        if parts[:2] == ["dns", "edit"]:
            self.writes.append(("edit", parts[3], body["type"], body["content"]))
            self.records[parts[3]] = self.from_body(body)
            return 200, {"status": "SUCCESS"}
        if parts[:2] == ["dns", "delete"]:
            self.writes.append(("delete", parts[3], self.records.pop(parts[3])["content"]))
            return 200, {"status": "SUCCESS"}
        raise AssertionError(f"unexpected call {method} {url}")

    def forward_email(self, method, path, body):
        if path == f"/domains/{D}":
            if not self.fe_exists:
                return 404, {"message": "Domain does not exist"}
            return 200, {"name": D, "plan": self.plan, "zone_file": self.zone}
        if path == "/domains" and method == "POST":
            self.writes.append(("fe-create", body))
            self.fe_exists = True
            self.plan = body.get("plan", self.plan)
            return 200, {"name": D, "plan": self.plan, "zone_file": self.zone}
        if path.endswith("/verify-records"):
            if self.verified if self.verified is not None else "mx1.forwardemail.net" in self.find("MX"):
                return 200, "Domain's DNS records have been verified."
            return 400, {"statusCode": 400, "message": ["MX record not found"]}
        raise AssertionError(f"unexpected Forward Email call {method} {path}")

    @staticmethod
    def as_porkbun(record_id, r):
        content = r["content"]
        if r["type"] == "TXT" and len(content) > 255:
            content = quoted(content)  # Porkbun may return long TXT data split and quoted
        return {"id": record_id, "name": f"{r['name']}.{D}" if r["name"] else D, "type": r["type"],
                "content": content, "ttl": "600", "notes": None,
                "prio": str(r.get("prio", 0)) if r["type"] in ("MX", "SRV") else None}

    @staticmethod
    def from_body(body):
        return {"name": body["name"], "type": body["type"], "content": body["content"], "prio": body.get("prio", 0)}


class Run(unittest.TestCase):
    """Base: credentials files in a temporary home, and a call through the module's main().
    A script's main() exits; with `returns`, main() returns the exit code (mail.py)."""

    module = None
    argv0 = None
    returns = False

    def setUp(self):
        self.home = Path(tempfile.mkdtemp())
        self.files = {
            "forwardemail": self.home / "forwardemail" / "credentials",
            "porkbun": self.home / "porkbun" / "credentials",
        }
        self.write_credentials("forwardemail", "FORWARDEMAIL_API_KEY=fe\n")
        self.write_credentials("porkbun", "PORKBUN_API_KEY=pk1_x\nPORKBUN_SECRET_API_KEY='sk1_x'\n")
        self.saved = (ac.http, fc.CREDENTIALS, pc.PORKBUN_CREDENTIALS, pc.PORKBUN_ACCOUNTS)
        pc.PORKBUN_CREDENTIALS = self.files["porkbun"]
        pc.PORKBUN_ACCOUNTS = self.home / "porkbun" / "credentials.d"
        fc.CREDENTIALS = {self.files["forwardemail"]: ("FORWARDEMAIL_API_KEY",)}

    def tearDown(self):
        ac.http, fc.CREDENTIALS, pc.PORKBUN_CREDENTIALS, pc.PORKBUN_ACCOUNTS = self.saved

    def write_account(self, name, key, mode=0o600):
        """credentials.d/<name>, another Porkbun account whose API key is `key`."""
        self.files[name] = pc.PORKBUN_ACCOUNTS / name
        self.write_credentials(name, f"PORKBUN_API_KEY={key}\nPORKBUN_SECRET_API_KEY=sk1_{name}\n", mode)

    def write_credentials(self, service, text, mode=0o600):
        path = self.files[service]
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(text)
        path.chmod(mode)

    def argv(self, *argv):
        """The command line run_script passes; a script whose first argument is not the domain overrides it."""
        return [self.argv0, D, *argv]

    def run_script(self, apis, *argv):
        ac.http = apis.http
        out, err = io.StringIO(), io.StringIO()
        saved_argv, sys.argv = sys.argv, self.argv(*argv)
        try:
            with contextlib.redirect_stdout(out), contextlib.redirect_stderr(err):
                if self.returns:
                    try:
                        code = self.module.main()
                    except SystemExit as exit_:  # argparse refusing an argument
                        code = exit_.code
                else:
                    with self.assertRaises(SystemExit) as exit_:
                        self.module.main()
                    code = exit_.exception.code
        finally:
            sys.argv = saved_argv
        return code, out.getvalue() + err.getvalue()


class Configure(Run):
    """`mail.py configure example.com --service <service> ...`."""

    module = mail
    argv0 = "mail.py"
    returns = True
    service = "forwardemail"

    def argv(self, *argv):
        return [self.argv0, "configure", D, "--service", self.service, *argv]


def mx(apis):
    return sorted((r["content"], r["prio"]) for r in apis.records.values() if r["type"] == "MX")


# --- the standard checks --------------------------------------------------------------


class StandardChecks(Configure):
    def raw(self, *argv):
        """Run mail.py with exactly these arguments after the program name."""
        saved, self.argv = self.argv, lambda *a: ["mail.py", *argv]
        try:
            return self.run_script(self.apis)
        finally:
            self.argv = saved

    def setUp(self):
        super().setUp()
        self.apis = FakeApis(porkbun_new_domain())

    def test_a_name_that_is_not_a_domain_is_refused_before_any_call(self):
        for name in (".", "..", "", "example", "example..com", "example.com/aliases/x", "192.0.2.1"):
            with self.subTest(name=name):
                code, out = self.raw("configure", name, "--service", "fastmail", "--send", "--apply")
                self.assertEqual(code, 2, out)
                self.assertIn("not a domain name", out)
        self.assertEqual(self.apis.keys, set())
        self.assertEqual(self.apis.writes, [])

    def test_the_domain_is_checked_before_the_credentials(self):
        self.files["porkbun"].unlink()
        code, out = self.raw("configure", "..", "--service", "fastmail")
        self.assertEqual(code, 2)
        self.assertIn("not a domain name", out)

    def test_an_unknown_service_or_provider_is_refused(self):
        for argv, flag in ((("--service", "google"), "--service"), (("--service", "outlook"), "--service"),
                           (("--service", "fastmail", "--dns-provider", "godaddy"), "--dns-provider")):
            with self.subTest(argv=argv):
                code, out = self.raw("configure", D, *argv)
                self.assertEqual(code, 2, out)
                self.assertIn(f"argument {flag}: invalid choice", out)
        self.assertEqual(self.apis.keys, set())

    def test_the_service_is_required(self):
        code, out = self.raw("configure", D)
        self.assertEqual(code, 2)
        self.assertIn("--service", out)

    def test_a_flag_only_forward_email_reads_is_refused_for_another_service(self):
        code, out = self.raw("configure", D, "--service", "fastmail", "--catchall", "false")
        self.assertEqual(code, 2)
        self.assertIn("--catchall is read only with --service forwardemail", out)
        self.assertEqual(self.apis.keys, set())

    def test_a_domain_the_account_does_not_hold_is_refused_before_the_zone_is_read(self):
        self.apis.held = ()
        code, out = self.run_script(self.apis, "--send", "--receive", "--apply")
        self.assertEqual(code, 2)
        self.assertIn(f"no domain in Porkbun account default holds {D}", out)
        self.assertEqual(self.apis.fe_calls, [])
        self.assertEqual(self.apis.writes, [])

    def test_a_name_inside_a_zone_is_refused(self):
        code, out = self.raw("configure", f"mail.{D}", "--service", "fastmail", "--send")
        self.assertEqual(code, 2)
        self.assertIn(f"mail.{D} is a name in the zone {D}; configure takes the zone itself", out)
        self.assertEqual(self.apis.writes, [])

    def test_a_missing_key_refuses_before_any_call(self):
        self.write_credentials("forwardemail", "# nothing\n")
        code, out = self.run_script(self.apis, "--send", "--receive", "--apply")
        self.assertEqual(code, 2)
        self.assertIn("must set FORWARDEMAIL_API_KEY", out)
        self.assertEqual(self.apis.keys, set())
        self.assertEqual(self.apis.fe_calls, [])

    def test_a_credentials_file_readable_by_others_is_refused(self):
        self.write_credentials("porkbun", "PORKBUN_API_KEY=a\nPORKBUN_SECRET_API_KEY=b\n", mode=0o644)
        code, out = self.run_script(self.apis, "--send", "--apply")
        self.assertEqual(code, 2)
        self.assertIn("readable by others", out)

    def test_porkbun_api_access_off_stops_before_forward_email_is_touched(self):
        apis = FakeApis(porkbun_new_domain(), api_access=False)
        code, out = self.run_script(apis, "--send", "--receive", "--apply")
        self.assertEqual(code, 2)
        self.assertIn("API_ACCESS_DISABLED", out)
        self.assertEqual(apis.fe_calls, [])
        self.assertEqual(apis.writes, [])

    def test_json_carries_the_runs_text_and_exit_code(self):
        self.service = "fastmail"
        code, out = self.run_script(self.apis, "--send", "--json")
        self.assertEqual(code, 1)
        self.assertIn('"exit": 1', out)
        self.assertIn('"service": "fastmail"', out)
        self.assertIn("Dry run: nothing written", out)


# --- a run with neither --send nor --receive ------------------------------------------


class Report(Configure):
    service = "fastmail"

    def test_neither_flag_reports_both_directions_and_writes_nothing(self):
        apis = FakeApis(porkbun_new_domain())
        code, out = self.run_script(apis)
        self.assertEqual(code, 1)
        self.assertIn(f"Fastmail at {D}, to send:", out)
        self.assertIn(f"Fastmail at {D}, to receive:", out)
        self.assertIn(f"CREATE   CNAME fm1._domainkey.{D}", out)
        self.assertIn("in1-smtp.messagingengine.com", out)
        self.assertIn("Report only: nothing written", out)
        self.assertEqual(apis.writes, [])
        self.assertEqual(apis.rehearsals, [])

    def test_apply_without_send_or_receive_still_writes_nothing(self):
        apis = FakeApis(porkbun_new_domain())
        code, out = self.run_script(apis, "--apply", "--force")
        self.assertEqual(code, 1)
        self.assertIn("Report only: nothing written", out)
        self.assertEqual(apis.writes, [])

    def test_a_domain_set_up_for_both_reports_that_it_conforms(self):
        apis = FakeApis(porkbun_new_domain())
        self.run_script(apis, "--send", "--receive", "--apply")
        code, out = self.run_script(apis)
        self.assertEqual(code, 0, out)
        self.assertIn("to send: conforms", out)
        self.assertIn("to receive: conforms", out)

    def test_a_domain_set_up_to_send_reports_receive_drifting(self):
        apis = FakeApis(porkbun_new_domain())
        self.run_script(apis, "--send", "--apply")
        code, out = self.run_script(apis)
        self.assertEqual(code, 1, out)
        self.assertIn("to send: conforms", out)
        self.assertIn("to receive: 2 rows not ok", out)


# --- Forward Email --------------------------------------------------------------------


class ZoneFile(unittest.TestCase):
    def test_every_record_is_read_in_porkbun_terms(self):
        records = {(r.sub, r.type, r.content, r.prio) for r in mf.parse_zone(ZONE, D)}
        self.assertEqual(len(records), WANTED)
        self.assertIn(("", "MX", "mx1.forwardemail.net", 0), records)
        self.assertIn(("fe-a1b2c3._domainkey", "TXT", DKIM, 0), records)
        self.assertIn(("_submission._tcp", "SRV", "1 587 smtp.forwardemail.net", 5), records)
        self.assertIn(("fe-bounces", "CNAME", "forwardemail.net", 0), records)

    def test_a_record_outside_the_zone_is_refused(self):
        with self.assertRaises(ac.Refusal):
            mf.parse_zone("other.org. 3600 IN MX 0 mx1.forwardemail.net.\n", D)

    def test_receiving_is_the_mx_and_the_forwarding_txt_and_verification_is_in_both(self):
        records = mf.parse_zone(ZONE + f'{D}.  3600 IN TXT   "forward-email=alice@example.net"\n', D)
        send, receive = mf.split(mf.canon(mf.mail_records(records), D), D)
        self.assertEqual(sorted((r.type, r.content) for r in receive),
                         [("MX", "mx1.forwardemail.net"), ("MX", "mx2.forwardemail.net"),
                          ("TXT", "forward-email-site-verification=AbCdEf1234"),
                          ("TXT", "forward-email=alice@example.net")])
        self.assertEqual(sorted((r.sub, r.type, r.content) for r in send),
                         [("", "TXT", "forward-email-site-verification=AbCdEf1234"),
                          ("", "TXT", "v=spf1 include:spf.forwardemail.net -all"), ("_dmarc", "TXT", CANON),
                          ("fe-a1b2c3._domainkey", "TXT", DKIM), ("fe-bounces", "CNAME", "forwardemail.net")])


class ForwardEmail(Configure):
    service = "forwardemail"


# The writes that bring porkbun_new_domain() to send and receive at Forward Email, as (action, type,
# name, content): what the dry run must show and --apply must write, no more and no less.
NINE = sorted([
    ("DELETE", "ALIAS", "", "pixie.porkbun.com"),
    ("DELETE", "TXT", "", "v=spf1 include:_spf.porkbun.com ~all"),
    ("EDIT", "MX", "", "mx1.forwardemail.net"),
    ("EDIT", "MX", "", "mx2.forwardemail.net"),
    ("CREATE", "TXT", "", "forward-email-site-verification=AbCdEf1234"),
    ("CREATE", "TXT", "", "v=spf1 include:spf.forwardemail.net -all"),
    ("CREATE", "TXT", "fe-a1b2c3._domainkey", DKIM),
    ("CREATE", "CNAME", "fe-bounces", "forwardemail.net"),
    ("EDIT", "TXT", "_dmarc", CANON),
])


class NewDomain(ForwardEmail):
    """A domain not on Forward Email (issue 5): the run that adds it writes no DNS, whatever the zone
    holds, so every DNS write has been shown by a dry run, its issued values included."""

    def rows(self, steps):
        return sorted((s.action, s.record.type, s.record.sub, s.record.content) for s in steps
                      if s.action in dr.CHANGES)

    def test_a_dry_run_says_apply_adds_it_and_writes_no_dns(self):
        for argv, how in ((("--send", "--receive"), "--apply"), ((), "--send or --receive with --apply")):
            with self.subTest(argv=argv):
                apis = FakeApis(porkbun_new_domain())
                code, out = self.run_script(apis, *argv)
                self.assertEqual(code, 1)
                self.assertIn(f"{D} is not on the account", out)
                self.assertIn(f"A run with {how} adds it there and writes no DNS", out)
                self.assertEqual(apis.writes, [])

    def test_apply_only_adds_it(self):
        for zone in (porkbun_new_domain(), another_mail_host(), fe_mx(10), []):
            for argv in (("--send",), ("--receive",), ("--send", "--receive"), ("--send", "--receive", "--force")):
                with self.subTest(zone=zone, argv=argv):
                    apis = FakeApis(zone)
                    code, out = self.run_script(apis, *argv, "--apply")
                    self.assertEqual(code, 1, out)
                    self.assertEqual(apis.writes, [("fe-create", {"domain": D})])
                    self.assertIn("No DNS written", out)
                    self.assertNotIn("verify-records", out)

    def test_the_next_dry_run_shows_the_nine_writes_and_apply_makes_those(self):
        apis, shown, written = FakeApis(porkbun_new_domain()), [], []
        self.run_script(apis, "--send", "--receive", "--apply")
        show, write = dr.show, pc.Porkbun.write
        dr.show = lambda steps, domain: (shown.append(list(steps)), show(steps, domain))
        pc.Porkbun.write = lambda zone, step: (written.append(step), write(zone, step))
        try:
            code, out = self.run_script(apis, "--send", "--receive")
            self.assertEqual(code, 1, out)
            self.assertEqual(self.rows(shown[0]), NINE)
            self.assertEqual(written, [])
            code, out = self.run_script(apis, "--send", "--receive", "--apply")
        finally:
            dr.show, pc.Porkbun.write = show, write
        self.assertEqual(code, 0, out)
        self.assertEqual(self.rows(written), NINE)
        self.assertIn("verify-records: verified", out)

    def test_another_hosts_mx_stay_without_force_once_it_is_added(self):
        apis = FakeApis(another_mail_host())
        self.run_script(apis, "--receive", "--apply")
        code, out = self.run_script(apis, "--receive")
        self.assertIn("another mail host; needs --force", out)
        code, out = self.run_script(apis, "--receive", "--apply")
        self.assertEqual(code, 1, out)
        self.assertEqual(apis.find("MX"), ["mx.example.net"])

    def test_an_account_on_the_free_plan_is_told_so_by_the_next_dry_run(self):
        apis = FakeApis(porkbun_new_domain(), plan="free", zone=FREE_ZONE)
        code, out = self.run_script(apis, "--send", "--apply")
        self.assertEqual((code, apis.writes), (1, [("fe-create", {"domain": D})]), out)
        code, out = self.run_script(apis, "--send")
        self.assertEqual(code, 2, out)
        self.assertIn("free plan does not send", out)


class Apply(ForwardEmail):
    def setUp(self):
        super().setUp()
        self.apis = FakeApis(porkbun_new_domain())
        for _ in ("adds the domain", "writes its DNS"):
            self.code, self.out = self.run_script(self.apis, "--send", "--receive", "--apply", "--catchall", "false")

    def test_creates_the_domain_then_converges_and_verifies(self):
        self.assertEqual(self.code, 0, self.out)
        self.assertEqual(self.apis.writes[0], ("fe-create", {"domain": D, "catchall": False}))
        self.assertIn("After apply: 0 rows not ok", self.out)
        self.assertIn("verify-records: verified", self.out)

    def test_porkbuns_forwarding_mx_are_replaced(self):
        self.assertEqual(self.apis.find("MX"), ["mx1.forwardemail.net", "mx2.forwardemail.net"])

    def test_porkbuns_spf_is_replaced_and_other_apex_txt_kept(self):
        txt = self.apis.find("TXT")
        self.assertIn("v=spf1 include:spf.forwardemail.net -all", txt)
        self.assertIn("google-site-verification=keepme", txt)
        self.assertEqual(sum(t.startswith("v=spf1") for t in txt), 1)

    def test_the_canon_dmarc_replaces_p_none_without_force(self):
        self.assertEqual(self.apis.find("TXT", "_dmarc"), [CANON])

    def test_parking_at_the_names_written_is_deleted_and_the_rest_and_ns_kept(self):
        self.assertEqual(self.apis.find("ALIAS"), [])  # the apex: mail writes its MX and TXT there
        self.assertEqual(self.apis.find("CNAME", "*"), ["pixie.porkbun.com"])  # no mail record at *
        self.assertEqual(self.apis.find("NS"), ["curitiba.porkbun.com", "salvador.porkbun.com"])

    def test_a_second_apply_writes_nothing(self):
        before = len(self.apis.writes)
        code, out = self.run_script(self.apis, "--send", "--receive", "--apply")
        self.assertEqual(code, 0, out)
        self.assertEqual(len(self.apis.writes), before)

    def test_the_old_mx_are_updated_in_place_so_the_apex_always_has_mx(self):
        edits = [w for w in self.apis.writes if w[0] != "fe-create" and "forwardemail" in w[-1] and "mx" in w[-1]]
        self.assertEqual([w[0] for w in edits], ["edit", "edit"])
        self.assertFalse([w for w in self.apis.writes if w[0] == "delete" and w[2].startswith("fwd")])

    def test_a_duplicate_dmarc_is_deleted_only_with_force(self):
        apis = FakeApis([{"name": "_dmarc", "type": "TXT", "content": CANON}] * 2, fe_exists=True)
        code, out = self.run_script(apis, "--send", "--apply")
        self.assertEqual(code, 1, out)
        self.assertIn("deletes a DMARC record; needs --force", out)
        self.assertEqual(apis.find("TXT", "_dmarc"), [CANON, CANON])
        code, out = self.run_script(apis, "--send", "--apply", "--force")
        self.assertEqual(code, 0, out)
        self.assertEqual(apis.find("TXT", "_dmarc"), [CANON])


class Direction(ForwardEmail):
    """--send and --receive pick their own records; both may be given."""

    def test_send_alone_touches_no_mx(self):
        apis = FakeApis(porkbun_new_domain(), fe_exists=True)
        code, out = self.run_script(apis, "--send", "--apply")
        self.assertEqual(code, 0, out)
        self.assertEqual(apis.find("MX"), ["fwd1.porkbun.com", "fwd2.porkbun.com"])
        self.assertEqual(apis.find("CNAME", "fe-bounces"), ["forwardemail.net"])
        self.assertIn("forward-email-site-verification=AbCdEf1234", apis.find("TXT"))

    def test_receive_alone_sets_the_mx_and_verification_and_no_dkim(self):
        apis = FakeApis(porkbun_new_domain(), fe_exists=True)
        code, out = self.run_script(apis, "--receive", "--apply")
        self.assertEqual(code, 0, out)
        self.assertEqual(apis.find("MX"), ["mx1.forwardemail.net", "mx2.forwardemail.net"])
        self.assertIn("forward-email-site-verification=AbCdEf1234", apis.find("TXT"))
        self.assertEqual(apis.find("TXT", "fe-a1b2c3._domainkey"), [])
        self.assertIn("verify-records: verified", out)


class AnotherMailHost(ForwardEmail):
    """An apex MX that is not Forward Email's is kept and shown unless --force is passed."""

    def test_without_force_the_other_mx_stay_and_are_shown(self):
        apis = FakeApis(another_mail_host(), fe_exists=True)
        code, out = self.run_script(apis, "--send", "--receive", "--apply")
        self.assertEqual(code, 1, out)
        self.assertEqual(apis.find("MX"), ["mx.example.net"])
        self.assertIn("CONFLICT MX", out)
        self.assertIn("another mail host; needs --force", out)

    def test_without_force_the_apex_is_held_and_other_names_are_written(self):
        apis = FakeApis(another_mail_host(), fe_exists=True)
        self.run_script(apis, "--send", "--receive", "--apply")
        self.assertIn("v=spf1 include:_spf.porkbun.com ~all", apis.find("TXT"))
        self.assertEqual(apis.find("ALIAS"), ["pixie.porkbun.com"])
        self.assertEqual(apis.find("TXT", "fe-a1b2c3._domainkey"), [DKIM])

    def test_a_dry_run_shows_the_other_mx(self):
        apis = FakeApis(another_mail_host(), fe_exists=True)
        code, out = self.run_script(apis, "--receive")
        self.assertEqual(code, 1)
        self.assertIn("another mail host; needs --force", out)
        self.assertEqual(apis.writes, [])

    def test_with_force_the_other_mx_are_replaced(self):
        apis = FakeApis(another_mail_host(), fe_exists=True)
        code, out = self.run_script(apis, "--receive", "--apply", "--force")
        self.assertEqual(code, 0, out)
        self.assertEqual(apis.find("MX"), ["mx1.forwardemail.net", "mx2.forwardemail.net"])

    def test_porkbuns_forwarding_mx_are_no_mail_host_and_are_edited_in_place(self):
        apis = FakeApis(porkbun_new_domain(), fe_exists=True)
        code, out = self.run_script(apis, "--receive", "--apply")
        self.assertEqual(code, 0, out)
        self.assertNotIn("another mail host", out)
        self.assertEqual(apis.find("MX"), ["mx1.forwardemail.net", "mx2.forwardemail.net"])
        self.assertEqual([w for w in apis.writes if w[0] == "delete" and str(w[-1]).startswith("fwd")], [])
        self.assertEqual(len([w for w in apis.writes if w[0] == "edit" and w[2] == "MX"]), 2)

    def test_forward_emails_own_mx_need_no_force(self):
        mxs = [{"name": "", "type": "MX", "content": f"mx{i}.forwardemail.net", "prio": 0} for i in (1, 2)]
        apis = FakeApis(mxs, fe_exists=True)
        code, out = self.run_script(apis, "--receive", "--apply")
        self.assertEqual(code, 0, out)
        self.assertNotIn("another mail host", out)

    def test_forward_emails_own_mx_at_another_priority_are_edited_without_force(self):
        mxs = [{"name": "", "type": "MX", "content": f"mx{i}.forwardemail.net", "prio": 10} for i in (1, 2)]
        apis = FakeApis(mxs, fe_exists=True)
        code, out = self.run_script(apis, "--receive", "--apply")
        self.assertEqual(code, 0, out)
        self.assertNotIn("another mail host", out)
        self.assertEqual(apis.find("MX"), ["mx1.forwardemail.net", "mx2.forwardemail.net"])


class Dmarc(ForwardEmail):
    """Forward Email's zone file names its own DMARC; gantry's canon is written instead."""

    def test_the_canon_replaces_forward_emails_dmarc_without_force(self):
        apis = FakeApis([{"name": "_dmarc", "type": "TXT", "content": FE_DMARC}], fe_exists=True)
        code, out = self.run_script(apis, "--send", "--apply")
        self.assertEqual(code, 0, out)
        self.assertEqual(apis.find("TXT", "_dmarc"), [CANON])

    def test_forward_emails_dmarc_is_never_written(self):
        apis = FakeApis(porkbun_new_domain(), fe_exists=True)
        self.run_script(apis, "--send", "--receive", "--apply")
        self.assertEqual(apis.find("TXT", "_dmarc"), [CANON])
        self.assertFalse([w for w in apis.writes if "forwardemail.net;" in str(w[-1]) and "DMARC" in str(w[-1])])

    def test_the_canon_in_another_order_and_spacing_is_left_as_it_is(self):
        held = "v=DMARC1;rua=mailto:dmarc@example.com ; pct=100;P=reject;"
        apis = FakeApis([{"name": "_dmarc", "type": "TXT", "content": held}], fe_exists=True)
        code, out = self.run_script(apis, "--send", "--apply")
        self.assertEqual(code, 0, out)
        self.assertEqual(apis.find("TXT", "_dmarc"), [held])
        self.assertFalse([w for w in apis.writes if "DMARC" in str(w[-1])])

    def test_the_canon_already_there_is_unchanged(self):
        apis = FakeApis([{"name": "_dmarc", "type": "TXT", "content": CANON}], fe_exists=True)
        code, out = self.run_script(apis, "--send", "--apply")
        self.assertEqual(code, 0, out)
        self.assertFalse([w for w in apis.writes if "DMARC" in str(w[-1])])


class Conflicts(ForwardEmail):
    def test_a_cname_wanted_where_another_type_exists_is_not_applied(self):
        apis = FakeApis(porkbun_new_domain() + [{"name": "fe-bounces", "type": "A", "content": "192.0.2.4"}],
                        fe_exists=True)
        code, out = self.run_script(apis, "--send", "--receive", "--apply")
        self.assertEqual(code, 1)
        self.assertIn("CONFLICT CNAME fe-bounces.example.com", out)
        self.assertEqual(apis.find("A", "fe-bounces"), ["192.0.2.4"])

    def test_two_spf_records_are_not_merged(self):
        apis = FakeApis(porkbun_new_domain() + [{"name": "", "type": "TXT", "content": "v=spf1 mx -all"},
                                                {"name": "", "type": "TXT", "content": "v=spf1 a -all"}],
                        fe_exists=True)
        code, out = self.run_script(apis, "--send", "--receive", "--apply")
        self.assertEqual(code, 1)
        self.assertIn("2 SPF records at the apex", out)


class Accounts(ForwardEmail):
    def test_account_reads_its_own_porkbun_file_and_not_the_default(self):
        self.write_account("acme", "pk1_acme")
        self.files["porkbun"].unlink()
        apis = FakeApis(porkbun_new_domain(), fe_exists=True)
        code, out = self.run_script(apis, "--send", "--receive", "--dns-account", "acme")
        self.assertEqual(code, 1, out)  # a dry run with changes pending
        self.assertEqual(apis.keys, {"pk1_acme"})

    def test_account_is_not_a_configure_flag(self):
        self.write_account("acme", "pk1_acme")
        code, out = self.run_script(FakeApis(porkbun_new_domain(), fe_exists=True), "--send", "--account", "acme")
        self.assertEqual(code, 2)
        self.assertIn("unrecognized arguments: --account", out)

    def test_a_domain_not_in_the_account_names_dns_account(self):
        self.write_account("acme", "pk1_acme")
        code, out = self.run_script(FakeApis(porkbun_new_domain(), held=()), "--send")
        self.assertEqual(code, 2)
        self.assertIn("other accounts: acme (pass --dns-account NAME)", out)


# --- pass 2: leave alone what does not break, fix what differs, create what is missing ---


FREE_ZONE = f"""{D}.  3600 IN MX    0 mx1.forwardemail.net.
{D}.  3600 IN MX    0 mx2.forwardemail.net.
{D}.  3600 IN TXT   "forward-email=alice@example.net"
"""


def fe_mx(prio, order=(1, 2)):
    return [{"name": "", "type": "MX", "content": f"mx{i}.forwardemail.net", "prio": prio} for i in order]


class MxByHost(ForwardEmail):
    """Rule 1: an MX is matched by host, then its priority compared."""

    def test_a_host_at_another_priority_keeps_its_record_and_only_its_priority_changes(self):
        apis = FakeApis(fe_mx(10, order=(2, 1)), fe_exists=True)  # ids 100: mx2, 101: mx1
        code, out = self.run_script(apis, "--receive", "--apply")
        self.assertEqual(code, 0, out)
        self.assertEqual((apis.records["100"]["content"], apis.records["100"]["prio"]), ("mx2.forwardemail.net", 0))
        self.assertEqual((apis.records["101"]["content"], apis.records["101"]["prio"]), ("mx1.forwardemail.net", 0))
        self.assertNotIn("another mail host", out)


class OnlyWhatMailNeeds(ForwardEmail):
    """Rule 3: the zone file's SRV and autoconfig CNAME are not written; ones there stay."""

    def test_srv_and_autoconfig_are_not_created(self):
        apis = FakeApis(porkbun_new_domain(), fe_exists=True)
        code, out = self.run_script(apis, "--send", "--receive", "--apply")
        self.assertEqual(code, 0, out)
        self.assertEqual([r for r in apis.records.values() if r["type"] == "SRV"], [])
        self.assertEqual(apis.find("CNAME", "autoconfig"), [])
        self.assertEqual(apis.find("CNAME", "fe-bounces"), ["forwardemail.net"])

    def test_ones_already_there_are_left_alone(self):
        mine = [{"name": "autoconfig", "type": "CNAME", "content": "autoconfig.example.net"},
                {"name": "_submission._tcp", "type": "SRV", "content": "1 587 smtp.example.net", "prio": 10}]
        apis = FakeApis(porkbun_new_domain() + mine, fe_exists=True)
        code, out = self.run_script(apis, "--send", "--receive", "--apply")
        self.assertEqual(code, 0, out)
        self.assertEqual(apis.find("CNAME", "autoconfig"), ["autoconfig.example.net"])
        self.assertEqual(apis.find("SRV", "_submission._tcp"), ["1 587 smtp.example.net"])


class ParkingAtOtherNames(ForwardEmail):
    """Rule 4: a Porkbun placeholder at a name mail does not write is left alone."""

    def test_a_parking_alias_at_another_name_stays(self):
        apis = FakeApis(porkbun_new_domain() + [{"name": "whatsapp", "type": "ALIAS", "content": "uixie.porkbun.com"}],
                        fe_exists=True)
        code, out = self.run_script(apis, "--send", "--receive", "--apply")
        self.assertEqual(code, 0, out)
        self.assertEqual(apis.find("ALIAS", "whatsapp"), ["uixie.porkbun.com"])
        self.assertNotIn("whatsapp", out)


class EveryRowListed(ForwardEmail):
    """Rule 5: a dry run lists every row at a held name, marked; none of them is written."""

    def test_the_writes_at_a_held_apex_are_listed_as_needing_force(self):
        apis = FakeApis(another_mail_host(), fe_exists=True)
        code, out = self.run_script(apis, "--send", "--receive")
        self.assertEqual(code, 1, out)
        self.assertIn(f"CONFLICT MX    {D}", out)
        held = [line for line in out.splitlines() if line.lstrip().startswith("HELD")]
        self.assertTrue(any("TXT" in line and "spf" in line and line.endswith("needs --force]") for line in held), out)
        self.assertTrue(any("ALIAS" in line and "pixie.porkbun.com" in line for line in held), out)
        code, out = self.run_script(apis, "--send", "--receive", "--apply")
        self.assertEqual(apis.find("ALIAS"), ["pixie.porkbun.com"])
        self.assertIn("v=spf1 include:_spf.porkbun.com ~all", apis.find("TXT"))


class Interrupt(Exception):
    """Stands in for Ctrl-C; an Exception, so unittest keeps running."""


class WritesAsTheyLand(ForwardEmail):
    """Rule 6: --apply prints each write as it lands, so a run stopped part way shows it."""

    def test_a_run_stopped_at_the_second_write_has_printed_the_first(self):
        apis = FakeApis(porkbun_new_domain(), fe_exists=True)
        http = apis.http

        def stop_at_the_second_write(method, url, headers, body=None):
            if "/dns/" in url and "dryRun" not in (body or {}) and url.split("/dns/")[1].split("/")[0] in (
                    "create", "edit", "delete"):
                if len(apis.writes) == 1:
                    raise Interrupt
            return http(method, url, headers, body)

        apis.http = stop_at_the_second_write
        out = io.StringIO()
        ac.http = apis.http
        with contextlib.redirect_stdout(out), self.assertRaises(Interrupt):
            mail.main(["configure", D, "--service", "forwardemail", "--send", "--receive", "--apply"])
        written = [line for line in out.getvalue().splitlines() if line.endswith("written]")]
        self.assertEqual(len(written), 1, out.getvalue())
        self.assertIn("changes", out.getvalue())  # the plan was shown before the writes


class FreePlan(ForwardEmail):
    """Rule 7: Forward Email's free plan does not send, so --send is refused."""

    def test_send_on_a_free_domain_is_refused_and_writes_nothing(self):
        apis = FakeApis(porkbun_new_domain(), fe_exists=True, plan="free", zone=FREE_ZONE)
        code, out = self.run_script(apis, "--send", "--apply")
        self.assertEqual(code, 2, out)
        self.assertIn("free plan does not send", out)
        self.assertEqual(apis.writes, [])
        self.assertIn("v=spf1 include:_spf.porkbun.com ~all", apis.find("TXT"))

    def test_send_with_plan_free_for_a_new_domain_is_refused_before_it_is_added(self):
        apis = FakeApis(porkbun_new_domain(), zone=FREE_ZONE)
        code, out = self.run_script(apis, "--send", "--apply", "--plan", "free")
        self.assertEqual(code, 2, out)
        self.assertEqual(apis.writes, [])
        self.assertEqual(apis.fe_calls, [])

    def test_receive_on_a_free_domain_is_set(self):
        apis = FakeApis(porkbun_new_domain(), fe_exists=True, plan="free", zone=FREE_ZONE)
        code, out = self.run_script(apis, "--receive", "--apply")
        self.assertEqual(code, 0, out)
        self.assertEqual(apis.find("MX"), ["mx1.forwardemail.net", "mx2.forwardemail.net"])


class NotVerified(ForwardEmail):
    """Rule 8: Porkbun conforming does not end at 0 when Forward Email does not verify."""

    def test_not_verified_exits_1(self):
        zone = fe_mx(0) + [{"name": "", "type": "TXT", "content": "forward-email-site-verification=AbCdEf1234"}]
        apis = FakeApis(zone, fe_exists=True, verified=False)
        code, out = self.run_script(apis, "--receive", "--apply")
        self.assertEqual(code, 1, out)
        self.assertIn("0 changes", out)
        self.assertIn("verify-records: NOT verified", out)


class PreflightBlocker(Configure):
    """A Porkbun preflight blocker counts only when the run has changes to make."""

    def conforming(self, service, *scope):
        self.service = service
        apis = FakeApis(porkbun_new_domain(), fe_exists=True)
        code, out = self.run_script(apis, *scope, "--apply")
        self.assertEqual(code, 0, out)
        apis.blockers = ["dnssec-active"]
        return apis

    def test_a_no_op_exits_0_and_still_prints_the_blocker(self):
        for service in ("fastmail", "forwardemail"):
            for scope in (("--send",), ("--send", "--receive")):
                with self.subTest(service=service, scope=scope):
                    apis = self.conforming(service, *scope)
                    for run in (scope, scope + ("--apply",)):
                        code, out = self.run_script(apis, *run)
                        self.assertEqual(code, 0, out)
                        self.assertIn("0 changes", out)
                        self.assertIn("blockers=['dnssec-active']", out)

    def test_a_report_with_nothing_to_change_exits_0(self):
        apis = self.conforming("fastmail", "--send", "--receive")
        code, out = self.run_script(apis)
        self.assertEqual(code, 0, out)
        self.assertIn("blockers=['dnssec-active']", out)

    def test_a_run_with_a_change_keeps_exit_1(self):
        self.service = "fastmail"
        for argv in (("--send",), ("--send", "--apply"), ()):
            with self.subTest(argv=argv):
                apis = FakeApis(porkbun_new_domain(), blockers=["dnssec-active"])
                code, out = self.run_script(apis, *argv)
                self.assertEqual(code, 1, out)
                self.assertIn("blockers=['dnssec-active']", out)


class Docs(unittest.TestCase):
    """Rule 9: the help states the canon whole; the skill keeps the prerequisites, undo and exit 2."""

    def test_the_help_states_the_canon_in_full(self):
        self.assertIn(md.dmarc_canon("<domain>"), mail.__doc__)

    def test_the_skill_keeps_prerequisites_undo_and_the_exit_2_rule(self):
        text = (SKILLS / "qux-mail" / "SKILL.md").read_text()
        configure = text[text.index("## Configure"):text.index("## Exit and files")]
        for part in ("`read` and `dns` permissions", "API access", "Porkbun's nameservers", "HTTP 402",
                     "porkbun.py history <domain>", "porkbun.py restore <domain> <point>",
                     "IF the exit code is 2, THEN report the refusal message; do not work around it."):
            with self.subTest(part=part):
                self.assertIn(part, configure)


class AService(Configure):
    """Rule 10: a service is one module and one row in SERVICES; it declares its own flags."""

    service = "acme"

    class Acme:
        label = "Acme Mail"
        flags = {"--acme-region": {"choices": ("eu", "us"), "help": "acme only"}}

        def credentials(self):
            return {}

        def prepare(self, ctx):
            region = ctx.args.acme_region or "us"
            return [], [dr.Record("", "MX", f"mx.{region}.acme.example", 10, 3600)], None

        def by_hand(self, domain, send, receive):
            return ["At Acme, by hand: nothing."]

        def after(self, ctx):
            return False

    def setUp(self):
        super().setUp()
        self.mc = sys.modules["mail_configure"]
        self.mc.SERVICES["acme"] = self.Acme()
        self.addCleanup(self.mc.SERVICES.pop, "acme")

    def test_a_row_in_services_is_a_service_with_its_own_flag(self):
        apis = FakeApis(porkbun_new_domain())
        code, out = self.run_script(apis, "--receive", "--apply", "--acme-region", "eu")
        self.assertEqual(code, 0, out)
        self.assertEqual(apis.find("MX"), ["mx.eu.acme.example"])
        self.assertIn("At Acme, by hand: nothing.", out)

    def test_its_row_runs_the_service_contract(self):
        self.assertIn("acme", service_contract(self))

    def test_its_flag_is_refused_with_another_service(self):
        self.service = "fastmail"
        code, out = self.run_script(FakeApis(porkbun_new_domain()), "--send", "--acme-region", "eu")
        self.assertEqual(code, 2, out)
        self.assertIn("--acme-region is read only with --service acme", out)


class MemoryZone:
    """A second DNS provider's zone, in memory and in this test only: a dns_records.Zone written
    from the Protocol's words, not from Porkbun's class. Its placeholder is an MX to
    parked.memory.example."""

    label = "Memory"

    def __init__(self, records):
        self.domain = D
        self.warnings = []
        self.held = {str(i): dr.Record(r["name"], r["type"], r["content"], r.get("prio", 0), 300, str(i))
                     for i, r in enumerate(records, 1)}
        self.next_id = 100
        self.writes = []

    def banner(self):
        pass

    def records(self):
        return list(self.held.values())

    def placeholder(self, record):
        return "Memory parking" if record.content == "parked.memory.example" else ""

    def write(self, step):
        self.writes.append((step.action, step.record.type, step.record.content))
        if step.action == "DELETE":
            del self.held[step.id]
        elif step.action == "EDIT":
            self.held[step.id] = step.record._replace(id=step.id)
        else:
            self.next_id += 1
            self.held[str(self.next_id)] = step.record._replace(id=str(self.next_id), ttl=step.record.ttl or 300)

    def rehearse(self, steps):
        return steps

    def preflight(self):
        return [], []

    def undo(self):
        return ""

    def at(self, rtype, sub=""):
        return sorted((r.content, r.prio) if rtype == "MX" else r.content
                      for r in self.held.values() if r.type == rtype and r.sub == sub)


class MemoryProvider:
    """A dns_records.Provider for MemoryZone: no credentials, one zone, D."""

    label = "Memory"
    account_help = "none, one zone in memory"

    def __init__(self, zone):
        self.zone = zone

    def credentials(self, account):
        return {}

    def zone_of(self, creds, name, account, flag):
        if not (name == D or name.endswith("." + D)):
            raise ac.Refusal(f"no zone at Memory holds {name}")
        return D

    def connect(self, creds, domain):
        return self.zone


class ASecondProvider(Configure):
    """n providers and m services are n + m modules: a provider added as one row in PROVIDERS
    runs every service, with no edit to a service module or to mail_configure.py."""

    def setUp(self):
        super().setUp()
        self.files["porkbun"].unlink()  # Porkbun is not read: no credentials file is needed
        self.zone = MemoryZone([{"name": "", "type": "MX", "content": "parked.memory.example", "prio": 10},
                                {"name": "", "type": "TXT", "content": "v=spf1 -all"},
                                {"name": "www", "type": "A", "content": "192.0.2.80"}])
        mc = sys.modules["mail_configure"]
        mc.PROVIDERS["memory"] = MemoryProvider(self.zone)
        self.addCleanup(mc.PROVIDERS.pop, "memory")

    def test_fastmail_runs_through_it(self):
        self.service = "fastmail"
        apis = FakeApis([])
        code, out = self.run_script(apis, "--dns-provider", "memory", "--send", "--receive", "--apply")
        self.assertEqual(code, 0, out)
        self.assertIn(f"Memory DNS for Fastmail at {D}, to send and receive", out)
        self.assertEqual(self.zone.at("MX"), [("in1-smtp.messagingengine.com", 10), ("in2-smtp.messagingengine.com", 20)])
        self.assertEqual(self.zone.at("CNAME", "fm1._domainkey"), [f"fm1.{D}.dkim.fmhosted.com"])
        self.assertEqual(self.zone.at("TXT"), ["v=spf1 include:spf.messagingengine.com -all"])
        self.assertEqual(self.zone.at("A", "www"), ["192.0.2.80"])  # not mail's: left alone
        self.assertEqual(apis.keys, set())  # no call reached Porkbun
        code, out = self.run_script(apis, "--dns-provider", "memory")
        self.assertEqual(code, 0, out)
        self.assertIn("to send: conforms", out)
        self.assertIn("to receive: conforms", out)

    def test_forwardemail_runs_through_it(self):
        self.service = "forwardemail"
        apis = FakeApis([], fe_exists=True, verified=True)
        code, out = self.run_script(apis, "--dns-provider", "memory", "--send", "--receive", "--apply")
        self.assertEqual(code, 0, out)
        self.assertNotIn("another mail host", out)  # the Memory placeholder MX is not a mail host's
        self.assertEqual(self.zone.at("MX"), [("mx1.forwardemail.net", 0), ("mx2.forwardemail.net", 0)])
        self.assertEqual(self.zone.at("TXT", "_dmarc"), [CANON])
        self.assertEqual(self.zone.at("CNAME", "fe-bounces"), ["forwardemail.net"])
        self.assertEqual(self.zone.at("TXT"), ["forward-email-site-verification=AbCdEf1234",
                                               "v=spf1 include:spf.forwardemail.net -all"])
        self.assertEqual(apis.keys, set())
        self.assertEqual([w for w in apis.writes if w[0] != "fe-create"], [])  # nothing written through Porkbun

    def test_its_row_runs_the_dns_provider_contract(self):
        self.write_credentials("porkbun", "PORKBUN_API_KEY=pk1_x\nPORKBUN_SECRET_API_KEY='sk1_x'\n")
        self.assertIn("memory", provider_contract(self))


OWN_SPF = quoted("v=spf1 include:spf.forwardemail.net -all")


class Perimeter(ForwardEmail):
    """Forward Email's zone_file is where an API reply becomes DNS writes: a record that
    records/forwardemail.toml does not declare, or a line whose fields do not parse, is refused
    (exit 2), named, by the dry run as by --apply, and nothing is written."""

    def refused(self, zone, named):
        for argv in ((), ("--send", "--receive"), ("--send", "--receive", "--apply")):
            apis = FakeApis(porkbun_new_domain(), fe_exists=True, zone=zone)
            code, out = self.run_script(apis, *argv)
            self.assertEqual(code, 2, out)
            self.assertNotIn("Traceback", out)
            self.assertIn(named, out)
            self.assertEqual(apis.writes, [])

    def test_a_txt_the_file_does_not_declare_is_refused(self):
        for name, value in (("_acme-challenge.", "token"), ("", "google-site-verification=other"),
                            ("evil._domainkey.", DKIM), ("fe-a.b._domainkey.", DKIM), ("_dmarc.www.", FE_DMARC),
                            ("www.", "forward-email-site-verification=AbCdEf1234")):
            with self.subTest(name=name, value=value):
                self.refused(ZONE + f"{name}{D}.  3600 IN TXT   {quoted(value)}\n",
                             "does not declare: TXT " + (name.rstrip(".") or "@"))

    def test_a_second_record_for_a_row_is_refused(self):
        for name, value in (("fe-d4e5f6._domainkey.", DKIM), ("", "forward-email-site-verification=Other"),
                            ("", "v=spf1 include:spf.forwardemail.net -all")):
            with self.subTest(name=name, value=value):
                self.refused(ZONE + f"{name}{D}.  3600 IN TXT   {quoted(value)}\n", "does not declare: TXT")

    def test_an_issued_value_adds_no_tag(self):
        for dkim in ("v=DKIM1; k=rsa; p=AAAA; t=y;", "v=DKIM1; k=rsa; p=AAAA;t=y;", "v=DKIM1; k=rsa; p=;"):
            with self.subTest(dkim=dkim):
                self.refused(ZONE.replace(quoted(DKIM), quoted(dkim)), dkim)

    def test_an_mx_at_a_priority_the_file_does_not_declare_is_refused(self):
        self.refused(ZONE.replace("0 mx1.", "5 mx1."), "does not declare: MX @ mx1.forwardemail.net prio=5")

    def test_the_free_plans_forwarding_txt_may_repeat(self):
        zone = FREE_ZONE + f'{D}.  3600 IN TXT   "forward-email=bob:bob@example.net"\n'
        apis = FakeApis(porkbun_new_domain(), fe_exists=True, plan="free", zone=zone)
        code, out = self.run_script(apis, "--receive", "--apply")
        self.assertEqual(code, 0, out)
        self.assertEqual([t for t in apis.find("TXT") if t.startswith("forward-email=")],
                         ["forward-email=alice@example.net", "forward-email=bob:bob@example.net"])

    def test_an_mx_or_cname_outside_forward_email_is_refused(self):
        for own, evil in (("0 mx1.forwardemail.net.", "0 mx.evil.net."),
                          ("0 mx1.forwardemail.net.", "0 mx1.forwardemail.net.evil.net."),
                          ("0 mx1.forwardemail.net.", "0 evilforwardemail.net."),
                          ("CNAME forwardemail.net.", "CNAME evil.net.")):
            with self.subTest(evil=evil):
                self.refused(ZONE.replace(own, evil), evil.split()[-1].rstrip("."))

    def test_an_spf_naming_anything_but_forward_email_is_refused(self):
        for spf in ("v=spf1 include:evil.net -all", "v=spf1 include:spf.forwardemail.net include:evil.net -all",
                    "v=spf1 redirect=evil.net", "v=spf1 include:spf.forwardemail.net ip4:203.0.113.1 -all",
                    "v=spf1 a:evil.net -all", "v=spf1 mx -all", "v=spf1 +all",
                    "v=spf1 include:spf.forwardemail.net ?all"):
            with self.subTest(spf=spf):
                self.refused(ZONE.replace(OWN_SPF, quoted(spf)), spf)

    def test_a_field_that_does_not_parse_is_refused_naming_the_line(self):
        for own, bad in ((f"{D}.  3600 IN MX    0 mx1", f"{D}. x IN MX    0 mx1"),
                         ("IN MX    0 mx1.forwardemail.net.", "IN MX    x mx1.forwardemail.net."),
                         ("IN MX    0 mx1.forwardemail.net.", "IN MX    0"),
                         ("SRV   5 1 587 smtp", "SRV   5 1 x smtp"),
                         ("SRV   5 1 587 smtp.forwardemail.net.", "SRV   5 1 587"),
                         ("SRV   5 1 587", "SRV   x 1 587")):
            with self.subTest(bad=bad):
                zone = ZONE.replace(own, bad, 1)
                line = next(x for x in zone.splitlines() if bad in x).strip()
                self.refused(zone, f"cannot read zone_file line: {line}")


class RecordFiles(ForwardEmail):
    """qux-dns/records/<owner>.toml: one file per DNS provider and mail service, and gantry's own."""

    def test_every_service_and_provider_has_its_file_and_there_is_no_other(self):
        mc = sys.modules["mail_configure"]
        self.assertEqual(sorted(p.name for p in dr.RECORDS.iterdir()),
                         sorted(f"{owner}.toml" for owner in (*mc.SERVICES, *mc.PROVIDERS, "gantry")))

    def test_every_row_a_service_declares_is_a_valid_record(self):
        for service in sys.modules["mail_configure"].SERVICES:
            for row in md.published(service, D):
                with self.subTest(service=service, row=row):
                    filled = row.record._replace(sub=row.record.sub.replace("<issued>", "x"),
                                                 content=row.record.content.replace("<issued>", "x"))
                    self.assertEqual(dr.valid(filled, D), "")
                    self.assertTrue(row.uses and set(row.uses) <= {"send", "receive"})

    def test_a_file_that_is_missing_or_not_toml_is_refused_and_named(self):
        saved = dr.RECORDS
        self.addCleanup(dr.declared.cache_clear)
        self.addCleanup(setattr, dr, "RECORDS", saved)
        dr.RECORDS = self.home
        for text in (None, "records = ["):
            with self.subTest(text=text):
                dr.declared.cache_clear()
                if text:
                    (self.home / "porkbun.toml").write_text(text)
                apis = FakeApis(porkbun_new_domain(), fe_exists=True)
                for service in ("fastmail", "forwardemail"):
                    self.service = service
                    code, out = self.run_script(apis, "--send", "--apply")
                    self.assertEqual(code, 2, out)
                    self.assertIn(f"cannot read {self.home}", out)
                self.assertEqual(apis.writes, [])


class NoRedirect(unittest.TestCase):
    """api_client.http refuses a redirect (exit 2): urllib would resend the request, credential
    headers and all, to wherever the Location names."""

    def serve(self, handler):
        server = http.server.HTTPServer(("127.0.0.1", 0), handler)
        threading.Thread(target=server.serve_forever, daemon=True).start()
        self.addCleanup(server.server_close)
        self.addCleanup(server.shutdown)
        return f"http://127.0.0.1:{server.server_port}"

    def test_a_redirect_is_refused_and_the_credentials_go_nowhere(self):
        seen = []

        class Landing(http.server.BaseHTTPRequestHandler):
            def do_GET(self):
                seen.append(dict(self.headers))
                self.send_response(200)
                self.send_header("Content-Length", "2")
                self.end_headers()
                self.wfile.write(b"{}")

            do_POST = do_GET

            def log_message(self, *args):
                pass

        landing = self.serve(Landing)

        class Redirect(http.server.BaseHTTPRequestHandler):
            def do_GET(self):
                self.send_response(int(self.path.strip("/")))
                self.send_header("Location", landing + "/landed")
                self.send_header("Content-Length", "0")
                self.end_headers()

            do_POST = do_GET

            def log_message(self, *args):
                pass

        origin = self.serve(Redirect)
        headers = {"Authorization": "Basic c2VjcmV0Og==", "X-API-Key": "pk1_secret"}
        for method, body in (("GET", None), ("POST", {"apikey": "pk1_secret"})):
            for status in (301, 302, 303, 307, 308):
                with self.subTest(method=method, status=status):
                    with self.assertRaises(ac.Refusal) as refused:
                        ac.http(method, f"{origin}/{status}", headers, body)
                    self.assertIn("redirect", str(refused.exception))
        self.assertEqual(seen, [])



# --- the contracts: each dns-provider and each service alone against the shared interface ----
#
# provider_contract and service_contract loop over the rows mail_configure holds when they run,
# so a row added to PROVIDERS or SERVICES runs them with no edit here. The outside APIs are the
# fakes in FakeApis (Porkbun, Forward Email); a provider or service whose API it does not answer
# fails its contract until its fake is added.


def provider_contract(test, extra=None):
    """The dns-provider contract for every row of mail_configure.PROVIDERS and of `extra`; the
    names it ran. Each provider: its credentials and connect give the Zone of D; records()
    returns only valid records (dns_records.valid); a write followed by records() shows the
    create, the edit and the delete; rehearse writes nothing; label, account_help,
    placeholder, preflight, undo and banner return their declared shapes."""
    rows = {**sys.modules["mail_configure"].PROVIDERS, **(extra or {})}
    for name, provider in rows.items():
        with test.subTest(provider=name):
            one_provider(test, provider)
    return list(rows)


def one_provider(test, provider):
    apis = FakeApis(porkbun_new_domain())
    ac.http = apis.http
    creds = ac.load_credentials(provider.credentials(None))
    test.assertEqual(provider.zone_of(creds, D, None, "--dns-account"), D)
    zone = provider.connect(creds, D)

    def at(record):
        return [r for r in zone.records() if r[:3] == record[:3]]

    with test.subTest(check="records() returns only valid records"):
        current = zone.records()
        test.assertTrue(current)
        test.assertEqual([(r, dr.valid(r, D)) for r in current if dr.valid(r, D)], [])
    with test.subTest(check="a write shows in records(): create, edit, delete"):
        for record, edited in ((dr.Record("contract", "TXT", "contract=1", 0, 600), "contract=2"),
                               (dr.Record("contract-mx", "MX", "mx1.contract.example", 10, 600), "mx2.contract.example")):
            zone.write(dr.Step("CREATE", record))
            [made] = at(record)
            test.assertEqual((made.prio, made.ttl), (record.prio, record.ttl))
            test.assertIsNotNone(made.id)
            new = record._replace(content=edited)
            zone.write(dr.Step("EDIT", new, made.id))
            test.assertEqual(at(record), [])
            [changed] = at(new)
            zone.write(dr.Step("DELETE", changed, changed.id))
            test.assertEqual(at(new), [])
    with test.subTest(check="rehearse writes nothing"):
        before = sorted(r[:5] for r in zone.records())
        steps = [dr.Step("CREATE", dr.Record("rehearsed", "TXT", "rehearsed=1", 0, 600))]
        rehearsed = zone.rehearse(steps)
        test.assertEqual(sorted(r[:5] for r in zone.records()), before)
        test.assertEqual([(s.action, s.record) for s in rehearsed], [(s.action, s.record) for s in steps])
    with test.subTest(check="the declared shapes"):
        test.assertIsInstance(provider.label, str)
        test.assertIsInstance(provider.account_help, str)
        test.assertEqual((zone.domain, type(zone.label), type(zone.warnings)), (D, str, list))
        test.assertEqual({type(zone.placeholder(r)) for r in zone.records()}, {str})
        blockers, warnings = zone.preflight()
        test.assertEqual((type(blockers), type(warnings)), (list, list))
        test.assertIsInstance(zone.undo(), str)
        with contextlib.redirect_stdout(io.StringIO()):
            test.assertIsNone(zone.banner())


# The zones a service is given: empty, holding a provider's placeholder, holding another mail host's MX.
SERVICE_ZONES = {
    "empty": [],
    "placeholder": [{"name": "", "type": "MX", "content": "parked.memory.example", "prio": 10}],
    "another mail host": [{"name": "", "type": "MX", "content": "mx.example.net", "prio": 10}],
}


def imports(module_name):
    """Every module `module_name` imports, read from its source with ast, and from the source of
    each module it imports that is a skill script, and so on."""
    found, todo, read = set(), [module_name], set()
    while todo:
        name = todo.pop()
        path = getattr(sys.modules.get(name), "__file__", None)
        if name in read or not path or (name != module_name and SKILLS not in Path(path).resolve().parents):
            continue
        read.add(name)
        for node in ast.walk(ast.parse(Path(path).read_text())):
            names = [a.name for a in node.names] if isinstance(node, ast.Import) else \
                [node.module] if isinstance(node, ast.ImportFrom) and node.module else []
            found.update(names)
            todo += names
    return found


def service_contract(test):
    """The service contract for every row of mail_configure.SERVICES; the names it ran. Each
    service: it imports no dns-provider module (ast); and in each of SERVICE_ZONES, for each
    scope, prepare() returns (send, receive, stop) with every record valid and inside the
    domain (dns_records.valid), writes nothing to the zone, and reaches no DNS provider's API.
    Its own outside API is the fake FakeApis answers (Forward Email; Fastmail calls none)."""
    mc = sys.modules["mail_configure"]
    providers = {type(p).__module__ for p in mc.PROVIDERS.values()} | {"porkbun_client"}
    for name, service in mc.SERVICES.items():
        with test.subTest(service=name, check="imports no dns-provider module"):
            test.assertEqual(imports(type(service).__module__) & providers, set())
        for zone_name, seed in SERVICE_ZONES.items():
            for send, receive in ((False, False), (True, False), (False, True), (True, True)):
                with test.subTest(service=name, zone=zone_name, send=send, receive=receive):
                    one_service(test, mc, name, service, seed, send, receive)
    return list(mc.SERVICES)


def one_service(test, mc, name, service, seed, send, receive):
    apis, urls = FakeApis([], fe_exists=True), []

    def http(method, url, headers, body=None):
        urls.append(url)
        return apis.http(method, url, headers, body)

    ac.http = http
    zone = MemoryZone(seed)
    args = argparse.Namespace(**{mc.dest(flag): None for flag in mc.owners()}, domain=D, service=name,
                              dns_provider="memory", dns_account=None, send=send, receive=receive,
                              apply=False, force=False, json=False)
    report = not (send or receive)
    ctx = mc.Context(args, D, ac.load_credentials(service.credentials()), zone, zone.records(),
                     send, receive, report, False, False)
    with contextlib.redirect_stdout(io.StringIO()):
        answer = service.prepare(ctx)
    test.assertEqual((type(answer), len(answer)), (tuple, 3))
    sends, receives, stop = answer
    test.assertTrue(stop is None or type(stop) is int)
    test.assertEqual(zone.writes, [])
    test.assertEqual([u for u in urls if u.startswith(pc.PB_API)], [])
    with test.subTest(check="every record is valid and inside the domain"):
        test.assertEqual([(r, dr.valid(r, D)) for r in [*sends, *receives] if dr.valid(r, D)], [])


class DnsProviderContract(Configure):
    """Every dns-provider alone against the shared interface: PROVIDERS and the in-memory one."""

    def test_every_dns_provider_meets_the_contract(self):
        mc = sys.modules["mail_configure"]
        names = provider_contract(self, {"memory": MemoryProvider(MemoryZone(SERVICE_ZONES["placeholder"]))})
        self.assertEqual(names, [*mc.PROVIDERS, "memory"])


class ServiceContract(Configure):
    """Every service alone against the shared interface, given a valid zone."""

    def test_every_service_meets_the_contract(self):
        self.assertEqual(service_contract(self), list(sys.modules["mail_configure"].SERVICES))

    def test_the_import_check_sees_a_dns_provider_import(self):
        self.assertIn("porkbun_client", imports("mail_configure"))
        self.assertIn("dns_records", imports("mail_forwardemail"))  # through mail_dns too


class ValidAtTheSeam(Configure):
    """A record a service asks for that is not valid (dns_records.valid) is refused, exit 2,
    before any plan: nothing is written."""

    service = "bad"

    def test_an_invalid_record_from_a_service_is_refused(self):
        mc = sys.modules["mail_configure"]
        for record in (dr.Record("", "MX", "mx.bad.example", "10", 3600),
                       dr.Record(f"mail.{D}", "MX", "mx.bad.example", 10, 3600),
                       dr.Record("", "MX", "MX.Bad.Example.", 10, 3600)):
            with self.subTest(record=record):
                bad = AService.Acme()
                bad.label, bad.flags = "Bad", {}
                bad.prepare = lambda ctx, record=record: ([], [record], None)
                mc.SERVICES["bad"] = bad
                self.addCleanup(mc.SERVICES.pop, "bad", None)
                apis = FakeApis(porkbun_new_domain())
                code, out = self.run_script(apis, "--receive", "--apply")
                self.assertEqual(code, 2, out)
                self.assertIn("Bad asked for a record that is not valid", out)
                self.assertEqual(apis.writes, [])


class DnsAccountHelp(unittest.TestCase):
    """--dns-account's help is each provider's own line; mail_configure.py names no provider's path."""

    def help(self):
        parser = argparse.ArgumentParser()
        sys.modules["mail_configure"].add_arguments(parser)
        return " ".join(parser.format_help().split())

    def test_mail_configure_names_no_providers_credentials_path(self):
        self.assertNotIn(".config/porkbun", (SKILLS / "qux-mail" / "mail_configure.py").read_text())

    def test_each_provider_supplies_its_own_line(self):
        mc = sys.modules["mail_configure"]
        mc.PROVIDERS["memory"] = MemoryProvider(MemoryZone([]))
        self.addCleanup(mc.PROVIDERS.pop, "memory")
        text = self.help()
        self.assertIn("(porkbun: ~/.config/porkbun/credentials.d/NAME; memory: none, one zone in memory; "
                      "default: its credentials file)", text)


if __name__ == "__main__":
    unittest.main()
