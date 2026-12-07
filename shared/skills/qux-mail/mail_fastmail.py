"""Fastmail (fastmail.com) for mail_configure.py: the records it asks a domain to publish, split
into what sending needs and what receiving needs, and the steps at Fastmail its API cannot do.

The records are data, qux-dns/records/fastmail.toml. Fastmail's API (JMAP) has no call that adds a
domain, so no Fastmail key is needed.
"""

import mail_dns


class FastmailService:
    label = "Fastmail"
    flags = {}

    def credentials(self):
        return {}

    def prepare(self, ctx):
        """(send records, receive records, stop): it never stops the run here."""
        rows = mail_dns.published("fastmail", ctx.domain)
        send, receive = ([row.record for row in rows if use in row.uses] for use in ("send", "receive"))
        return send, receive, None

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
