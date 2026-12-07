"""Forward Email (forwardemail.net) for mail_configure.py: the records it asks for, read from the
`zone_file` field of its domain object and held to the ones qux-dns/records/forwardemail.toml
declares: any other is refused. It names no DNS provider.

A domain not on Forward Email has no zone_file, so the run that adds it (--apply) writes no DNS;
the next dry run shows the records, the issued key and token included, and --apply writes those.

zone_file is built by helpers/get-zone-file.js in the forwardemail.net repo: `name. ttl IN TYPE
data` per line, names absolute, TXT quoted in 255-character strings.
"""

import re
import sys
from pathlib import Path

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE.parent / "qux-dns"))
import dns_records as dr  # noqa: E402
from api_client import Refusal  # noqa: E402
from dns_records import Record  # noqa: E402

import mail_dns  # noqa: E402

sys.path.insert(0, str(HERE.parent / "qux-forwardemail"))
import forwardemail_client as fc  # noqa: E402

ISSUED = "<issued>"  # in forwardemail.toml: a part Forward Email makes for each domain
FREE = "free"  # the plan that receives only: its zone_file has no SPF, DKIM or return path


def parse_zone(text, domain):
    """Forward Email's zone_file as neutral records (dns_records.Record).

    The reply is the perimeter where an API's text becomes DNS writes, so a line whose fields do
    not parse is refused (exit 2, the line named), and split() refuses a record not declared.
    """
    records = []
    for line in text.splitlines():
        line = line.strip()
        if not line or line.startswith(";"):
            continue
        try:
            records.append(read_line(line, domain))
        except ValueError as err:
            raise Refusal(f"cannot read zone_file line: {line}") from err
    if not records:
        raise Refusal("Forward Email returned an empty zone_file")
    return records


def read_line(line, domain):
    """One zone_file line as a Record; ValueError when a field does not parse."""
    parts = line.split(None, 4)
    if len(parts) != 5 or parts[2].upper() != "IN":
        raise ValueError(line)
    name, ttl, _, rtype, data = parts
    rtype = rtype.upper()
    prio = 0
    if rtype == "MX":
        prio_text, data = data.split(None, 1)
        prio = int(prio_text)
    elif rtype == "SRV":
        prio_text, data = data.split(None, 1)
        prio = int(prio_text)
        weight, port, target = data.split()
        data = f"{int(weight)} {int(port)} {target.rstrip('.')}"
    elif rtype == "TXT":
        if not dr.TXT_STRING.search(data):
            raise ValueError(line)
        data = dr.unquote_txt(data)
    return dr.normalize(Record(dr.to_sub(name, domain), rtype, data, prio, int(ttl)))


def mail_records(records):
    """The zone_file's records that mail needs to flow: the MX, every TXT (verification,
    forwarding, SPF, DKIM, DMARC) and the return-path CNAME (fe-bounces). The SRV and the
    autoconfig and autodiscover CNAMEs only help a mail client find its settings: they are not
    written, and ones already there are left alone."""
    return [r for r in records if r.type in ("MX", "TXT") or r.type == "CNAME" and r.sub.endswith("bounces")]


def declares(row, record):
    """True when `row` (mail_dns.Row) declares `record`: the same type and priority, and the same
    name and content but for the <issued> parts. An issued part of a name stays in its label; one
    of a value holds no space and no ';', so it cannot add a tag or a term."""
    def same(want, have, issued):
        return re.fullmatch(issued.join(re.escape(part) for part in want.split(ISSUED)), have)

    want = row.record
    return bool((want.type, want.prio) == (record.type, record.prio) and same(want.sub, record.sub, "[a-z0-9-]+")
                and same(want.content, record.content, r"[^\s;]+"))


def split(records, domain):
    """(send records, receive records) of `records`, as the row of forwardemail.toml that declares
    each says. A record no row declares is refused (exit 2), named, before any DNS write; a row
    declares one record unless it repeats, so a second DKIM key is refused too."""
    rows, send, receive = mail_dns.published("forwardemail", domain), [], []
    for record in records:
        row = next((row for row in rows if declares(row, record)), None)
        if row is None:
            prio = f" prio={record.prio}" if record.type == "MX" else ""
            raise Refusal("Forward Email's zone_file asks for a record that qux-dns/records/forwardemail.toml does "
                          f"not declare: {record.type} {record.sub or '@'} {record.content}{prio}")
        if not row.repeats:
            rows.remove(row)
        for use, found in (("send", send), ("receive", receive)):
            if use in row.uses:
                found.append(record)
    return send, receive


def canon(records, domain):
    """The zone_file's records with its DMARC record replaced by gantry's canon
    (mail_dns.dmarc_canon): Forward Email's sends the reports to its own address, away from
    the dmarc@ mailbox qux-mail-dmarc reads."""
    return [r._replace(content=mail_dns.dmarc_canon(domain)) if r.type == "TXT" and dr.is_dmarc(r.content) else r
            for r in records]


def refuse_free():
    raise Refusal("Forward Email's free plan does not send, so --send has nothing to write. "
                  "Run --receive alone, or choose a paid plan (--plan enhanced_protection or team)")


class ForwardEmailService:
    label = "Forward Email"
    flags = {
        "--plan": {"choices": (FREE, "enhanced_protection", "team"),
                   "help": "forwardemail, a domain it adds: its plan (default: the account's)"},
        "--catchall": {"metavar": "RECIPIENTS",
                       "help": "forwardemail, a domain it adds: 'false', or comma-separated recipients "
                               "(Forward Email's default forwards everything to the account's email)"},
    }

    def credentials(self):
        return fc.CREDENTIALS

    def client(self, ctx):
        return fc.ForwardEmail(ctx.creds["FORWARDEMAIL_API_KEY"])

    def prepare(self, ctx):
        """(send records, receive records, stop) from the domain's zone_file: stop is the exit
        code when the run stops here, else None.

        A domain not on Forward Email is added by --apply with --send or --receive, and the run
        stops there: no DNS is written that a dry run has not shown. --send on the free plan is
        refused (exit 2): that plan does not send.
        """
        if ctx.send and ctx.args.plan == FREE:
            refuse_free()
        fe = self.client(ctx)
        info = fe.domain(ctx.domain)
        if info is None:
            print(f"Forward Email: {ctx.domain} is not on the account.")
            if not ctx.apply:
                how = "--send or --receive with --apply" if ctx.report else "--apply"
                print(f"A run with {how} adds it there and writes no DNS. The next dry run shows its DNS records.")
                return [], [], 1
            settings = {"plan": ctx.args.plan} if ctx.args.plan else {}
            if ctx.args.catchall is not None:
                settings["catchall"] = fc.value_of("catchall", ctx.args.catchall)
            info = fe.create_domain(ctx.domain, settings)
            print(f"Forward Email: added {ctx.domain} (plan {info.get('plan', '?')}). No DNS written.")
            print("Run again without --apply to see its DNS records, then with --apply to write them.")
            return [], [], 1
        print(f"Forward Email: {ctx.domain} is on the account (plan {info.get('plan', '?')}).")
        if info.get("plan") == FREE:
            if ctx.send:
                refuse_free()
            print("Forward Email: the free plan does not send; only receiving is set.")
        if not info.get("zone_file"):
            raise Refusal("Forward Email returned no zone_file; the API key's user must be an admin of the domain")
        send, receive = split(canon(mail_records(parse_zone(info["zone_file"], ctx.domain)), ctx.domain), ctx.domain)
        return send, receive, None

    def by_hand(self, domain, send, receive):
        return []

    def after(self, ctx):
        """Forward Email's own check of the MX and TXT records, when receiving is in scope; True
        when it does not verify."""
        if not (ctx.receive or ctx.report):
            return False
        verified, message = self.client(ctx).verify(ctx.domain)
        print(f"\nForward Email verify-records: {'verified' if verified else 'NOT verified'}")
        if message:
            print(f"  {message}")
        return not verified


SERVICE = ForwardEmailService()
