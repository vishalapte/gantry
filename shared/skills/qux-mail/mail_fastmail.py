"""Fastmail (fastmail.com) for mail_configure.py: the records it asks a domain to publish, split
into what sending needs and what receiving needs, and the steps at Fastmail its API cannot do.

The records are the ones Fastmail's "Manual DNS configuration" page lists,
https://www.fastmail.help/hc/en-us/articles/360060591153: every entry has a 1-hour TTL.
Fastmail's API (JMAP) has no call that adds a domain, so no Fastmail key is needed.
"""

import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent / "qux-dns"))
from dns_records import Record  # noqa: E402

TTL = 3600


def send(domain):
    """The three DKIM CNAMEs and Fastmail's SPF, which is attached to an SPF record already there."""
    dkim = [Record(f"fm{n}._domainkey", "CNAME", f"fm{n}.{domain}.dkim.fmhosted.com", 0, TTL) for n in (1, 2, 3)]
    return dkim + [Record("", "TXT", "v=spf1 include:spf.messagingengine.com ?all", 0, TTL)]


def receive(domain):
    return [Record("", "MX", "in1-smtp.messagingengine.com", 10, TTL),
            Record("", "MX", "in2-smtp.messagingengine.com", 20, TTL)]


class FastmailService:
    label = "Fastmail"
    flags = {}

    def credentials(self):
        return {}

    def prepare(self, ctx):
        """(send records, receive records, stop): it never stops the run here."""
        return send(ctx.domain), receive(ctx.domain), None

    def by_hand(self, domain, sends, receives):
        use = ("; the MX stay where they are, so Fastmail sends only" if sends and not receives else
               "; the DKIM and SPF records are not set, so Fastmail receives only" if receives and not sends else "")
        return ["At Fastmail, by hand (its API cannot add a domain):",
                f"  1. Settings > Domains > Add domain: {domain}, with DNS managed elsewhere{use}.",
                "  2. Settings > Sending identities: add each address that sends from it.",
                f"  3. Send a test to another provider and look for dkim=pass header.d={domain}."]

    def after(self, ctx):
        return False


SERVICE = FastmailService()
