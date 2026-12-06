"""Tests for `mail.py configure --service fastmail`. Run: python3 -m unittest test_mail_configure_fastmail

Lives at the repo root for the reason test_git_boundary.py gives: a top-level file is never
installed. Uses the Porkbun fake from test_mail_configure and never touches the network or the
real credentials files. The records expected are those of Fastmail's "Manual DNS configuration"
page, written out here.
"""

import unittest

from test_mail_configure import D, Configure, FakeApis, another_mail_host, mx, porkbun_new_domain

DKIM = [f"fm{n}.{D}.dkim.fmhosted.com" for n in (1, 2, 3)]
FASTMAIL_MX = [("in1-smtp.messagingengine.com", 10), ("in2-smtp.messagingengine.com", 20)]


class Fastmail(Configure):
    service = "fastmail"


class DryRun(Fastmail):
    def test_pending_changes_are_shown_and_nothing_is_written(self):
        apis = FakeApis(porkbun_new_domain())
        code, out = self.run_script(apis, "--send")
        self.assertEqual(code, 1)
        for n in (1, 2, 3):
            self.assertIn(f"CREATE   CNAME fm{n}._domainkey.{D}", out)
        self.assertIn("Porkbun parking placeholder", out)
        self.assertIn("Porkbun forwarding placeholder", out)
        self.assertIn("Dry run: nothing written", out)
        self.assertEqual(apis.writes, [])

    def test_the_steps_at_fastmail_are_printed(self):
        code, out = self.run_script(FakeApis(porkbun_new_domain()), "--send")
        self.assertIn(f"Settings > Domains > Add domain: {D}", out)
        self.assertIn("Fastmail sends only", out)
        self.assertIn(f"dkim=pass header.d={D}", out)


class Send(Fastmail):
    def setUp(self):
        super().setUp()
        self.apis = FakeApis(porkbun_new_domain())
        self.code, self.out = self.run_script(self.apis, "--send", "--apply")
        self.assertEqual(self.code, 0, self.out)

    def test_converges(self):
        self.assertEqual(self.code, 0, self.out)
        self.assertIn("After apply: 0 rows not ok", self.out)

    def test_each_dkim_name_holds_its_cname(self):
        for n, target in zip((1, 2, 3), DKIM):
            self.assertEqual(self.apis.find("CNAME", f"fm{n}._domainkey"), [target])

    def test_porkbuns_spf_is_replaced_and_the_rest_kept(self):
        txt = self.apis.find("TXT")
        self.assertIn("v=spf1 include:spf.messagingengine.com ?all", txt)
        self.assertNotIn("v=spf1 include:_spf.porkbun.com ~all", txt)
        self.assertIn("google-site-verification=keepme", txt)

    def test_porkbuns_forwarding_mx_stay_without_receive(self):
        self.assertEqual(mx(self.apis), [("fwd1.porkbun.com", 10), ("fwd2.porkbun.com", 20)])
        self.assertFalse([w for w in self.apis.writes if "porkbun.com" in w[-1] and w[-1].startswith("fwd")])

    def test_another_mail_hosts_mx_are_left_alone(self):
        apis = FakeApis(another_mail_host())
        code, out = self.run_script(apis, "--send", "--apply")
        self.assertEqual(code, 0, out)
        self.assertEqual(mx(apis), [("mx.example.net", 10)])

    def test_parking_at_the_names_written_is_deleted_and_the_rest_and_ns_kept(self):
        self.assertEqual(self.apis.find("ALIAS"), [])  # the apex: the SPF is written there
        self.assertEqual(self.apis.find("CNAME", "*"), ["pixie.porkbun.com"])  # no mail record at *
        self.assertEqual(self.apis.find("NS"), ["curitiba.porkbun.com", "salvador.porkbun.com"])

    def test_a_second_apply_writes_nothing(self):
        before = len(self.apis.writes)
        code, out = self.run_script(self.apis, "--send", "--apply")
        self.assertEqual(code, 0, out)
        self.assertEqual(len(self.apis.writes), before)

    def test_dmarc_is_untouched(self):
        self.assertEqual(self.apis.find("TXT", "_dmarc"), ["v=DMARC1; p=none"])


class Receive(Fastmail):
    def test_receive_moves_porkbuns_forwarding_mx_in_place_without_force(self):
        apis = FakeApis(porkbun_new_domain())
        code, out = self.run_script(apis, "--send", "--receive", "--apply")
        self.assertEqual(code, 0, out)
        self.assertEqual(mx(apis), FASTMAIL_MX)
        self.assertEqual([w[0] for w in apis.writes if w[-1].endswith("messagingengine.com") and "smtp" in w[-1]],
                         ["edit", "edit"])
        self.assertNotIn("sends only", out)

    def test_receive_alone_sets_no_dkim(self):
        apis = FakeApis(porkbun_new_domain())
        code, out = self.run_script(apis, "--receive", "--apply")
        self.assertEqual(code, 0, out)
        self.assertEqual(mx(apis), FASTMAIL_MX)
        self.assertEqual(apis.find("CNAME", "fm1._domainkey"), [])
        self.assertIn("Fastmail receives only", out)

    def test_an_extra_forwarding_mx_is_deleted_without_force(self):
        apis = FakeApis(porkbun_new_domain()
                        + [{"name": "", "type": "MX", "content": "in1-smtp.messagingengine.com", "prio": 10}])
        code, out = self.run_script(apis, "--receive", "--apply")
        self.assertEqual(code, 0, out)
        self.assertEqual(mx(apis), FASTMAIL_MX)
        self.assertEqual([w[0] for w in apis.writes if w[0] == "delete" and w[-1].startswith("fwd")], ["delete"])

    def test_another_hosts_mx_are_held_without_force(self):
        apis = FakeApis(another_mail_host())
        code, out = self.run_script(apis, "--send", "--receive", "--apply")
        self.assertEqual(code, 1, out)
        self.assertEqual(mx(apis), [("mx.example.net", 10)])
        self.assertIn(f"CONFLICT MX    {D}", out)
        self.assertIn("another mail host; needs --force", out)
        self.assertEqual(apis.find("CNAME", "fm1._domainkey"), [DKIM[0]])

    def test_another_hosts_mx_are_replaced_with_force(self):
        apis = FakeApis(another_mail_host())
        code, out = self.run_script(apis, "--receive", "--apply", "--force")
        self.assertEqual(code, 0, out)
        self.assertEqual(mx(apis), FASTMAIL_MX)


class Records(Fastmail):
    def test_with_no_spf_fastmails_own_is_created(self):
        apis = FakeApis([r for r in porkbun_new_domain() if not r["content"].startswith("v=spf1")])
        code, out = self.run_script(apis, "--send", "--apply")
        self.assertEqual(code, 0, out)
        self.assertIn("v=spf1 include:spf.messagingengine.com ?all", apis.find("TXT"))

    def test_a_stale_dkim_cname_is_edited_in_place(self):
        apis = FakeApis([{"name": "fm1._domainkey", "type": "CNAME", "content": "fm1.old.example.net"}])
        code, out = self.run_script(apis, "--send", "--apply")
        self.assertEqual(code, 0, out)
        self.assertEqual(apis.find("CNAME", "fm1._domainkey"), [DKIM[0]])
        self.assertIn("was fm1.old.example.net", out)

    def test_a_txt_at_a_dkim_name_is_a_conflict_and_the_rest_is_written(self):
        apis = FakeApis(porkbun_new_domain() + [{"name": "fm1._domainkey", "type": "TXT", "content": "v=DKIM1; p=x"}])
        code, out = self.run_script(apis, "--send", "--apply")
        self.assertEqual(code, 1)
        self.assertIn(f"CONFLICT CNAME fm1._domainkey.{D}", out)
        self.assertEqual(apis.find("CNAME", "fm1._domainkey"), [])
        self.assertEqual(apis.find("CNAME", "fm2._domainkey"), [DKIM[1]])

    def test_two_spf_records_are_a_conflict(self):
        apis = FakeApis(porkbun_new_domain() + [{"name": "", "type": "TXT", "content": "v=spf1 mx -all"},
                                                {"name": "", "type": "TXT", "content": "v=spf1 a -all"}])
        code, out = self.run_script(apis, "--send", "--apply")
        self.assertEqual(code, 1)
        self.assertIn("2 SPF records at the apex", out)


class Accounts(Fastmail):
    def test_only_the_porkbun_credentials_are_needed(self):
        self.files["forwardemail"].unlink()
        code, out = self.run_script(FakeApis(porkbun_new_domain()), "--send", "--apply")
        self.assertEqual(code, 0, out)

    def test_account_reads_its_own_porkbun_file(self):
        self.write_account("acme", "pk1_acme")
        apis = FakeApis(porkbun_new_domain())
        code, out = self.run_script(apis, "--dns-account", "acme", "--send", "--apply")
        self.assertEqual(code, 0, out)
        self.assertEqual(apis.keys, {"pk1_acme"})


if __name__ == "__main__":
    unittest.main()
