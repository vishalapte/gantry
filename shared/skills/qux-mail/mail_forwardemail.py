"""Forward Email (forwardemail.net) for mail_configure.py: the records it asks for, read from the
`zone_file` field of its domain object, never from a list kept here, so a change on Forward
Email's side reaches the zone without editing this file. Adds the domain to Forward Email when
--apply asks for it. It reads the zone as neutral records and names no DNS provider.

zone_file is built by helpers/get-zone-file.js in the forwardemail.net repo: `name. ttl IN TYPE
data` per line, names absolute, TXT quoted in 255-character strings.
"""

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

# Apex TXT values that set up receiving: the forwarding rule, and the verification every use needs.
RECEIVE_TXT = ("forward-email=", "forward-email-site-verification=")
VERIFICATION = "forward-email-site-verification="
# Forward Email's own hosts are this name and the names under it: its MX, its return path, its
# SPF include. A domain not yet on the account has no zone_file to read them from, so an MX here
# is never another mail host's; and the zone_file is trusted to point nowhere else (own_host).
FE_DOMAIN = "forwardemail.net"
FREE = "free"  # the plan that receives only: its zone_file has no SPF, DKIM or return path


def parse_zone(text, domain):
    """Forward Email's zone_file as neutral records (dns_records.Record).

    The reply is the perimeter where an API's text becomes DNS writes, so a line is refused
    (exit 2, the line named) when a field does not parse, and when it would point the domain
    anywhere but Forward Email (trusted): an MX or CNAME whose target is not its own host, or
    an SPF record naming anything else.
    """
    records = []
    for line in text.splitlines():
        line = line.strip()
        if not line or line.startswith(";"):
            continue
        try:
            record = read_line(line, domain)
        except ValueError as err:
            raise Refusal(f"cannot read zone_file line: {line}") from err
        why = trusted(record)
        if why:
            raise Refusal(f"Forward Email's zone_file {why}, not Forward Email's own: {line}")
        records.append(record)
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


def trusted(record):
    """Why `record` from the zone_file points outside Forward Email, or "" when it does not:
    an MX or CNAME target, or an SPF term (include:, redirect=, a, mx, ip4, ip6, ptr, exists)
    that is not one of its own hosts (own_host), or an `all` that lets other senders pass
    (only -all and ~all are kept). Every other TXT (verification, forwarding,
    DKIM, DMARC, which canon() replaces) is kept as it is."""
    if record.type in ("MX", "CNAME") and not own_host(record.content):
        return f"points {record.type} {record.sub or '@'} at {record.content}"
    if record.type == "TXT" and dr.is_spf(record.content):
        for term in record.content.split()[1:]:
            body = term.lstrip("+").lower()
            kind, _, host = body.partition(":") if body.startswith("include:") else body.partition("=")
            if body in ("-all", "~all") or kind in ("include", "redirect") and own_host(host):
                continue
            return f"puts {term} in the SPF record"
    return ""


def mail_records(records):
    """The zone_file's records that mail needs to flow: the MX, every TXT (verification,
    forwarding, SPF, DKIM, DMARC) and the return-path CNAME (fe-bounces). The SRV and the
    autoconfig and autodiscover CNAMEs only help a mail client find its settings: they are not
    written, and ones already there are left alone."""
    return [r for r in records if r.type in ("MX", "TXT") or r.type == "CNAME" and r.sub.endswith("bounces")]


def split(records):
    """(send records, receive records) from the zone_file's records. Receiving is the apex MX and the apex
    TXT values in RECEIVE_TXT; sending is every other record. The verification TXT is in both,
    because Forward Email checks it for any use of the domain."""
    def receives(r):
        return r.sub == "" and (r.type == "MX" or r.type == "TXT" and r.content.startswith(RECEIVE_TXT))

    send = [r for r in records if not receives(r) or r.content.startswith(VERIFICATION)]
    return send, [r for r in records if receives(r)]


def canon(records, domain):
    """The zone_file's records with its DMARC record replaced by gantry's canon
    (mail_dns.DMARC_CANON): Forward Email's sends the reports to its own address, away from
    the dmarc@ mailbox qux-mail-dmarc reads."""
    return [r._replace(content=mail_dns.dmarc_canon(domain)) if r.type == "TXT" and dr.is_dmarc(r.content) else r
            for r in records]


def own_host(host):
    """True when `host` is Forward Email's: FE_DOMAIN or a name under it."""
    return host == FE_DOMAIN or host.endswith("." + FE_DOMAIN)


def real_mx(current, placeholder):
    """The apex MX that are neither the DNS provider's placeholders (`placeholder`) nor Forward
    Email's: another mail host's."""
    return [r for r in current if (r.sub, r.type) == ("", "MX") and not placeholder(r) and not own_host(r.content)]


def refuse_free(domain, added=False):
    was = f"; {domain} was added to Forward Email on it" if added else ""
    raise Refusal(f"Forward Email's free plan does not send, so --send has nothing to write{was}. "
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

        A domain not on Forward Email is added only by --apply with --send or --receive. With
        --receive and another mail host's MX at the apex, it is added and the DNS is left
        untouched unless --force is given: its MX are replaced only by --force. --send on the
        free plan is refused (exit 2): that plan does not send.
        """
        if ctx.send and ctx.args.plan == FREE:
            refuse_free(ctx.domain)
        fe = self.client(ctx)
        info = fe.domain(ctx.domain)
        added = info is None  # by this run, when it goes on past the dry run
        held = real_mx(ctx.current, ctx.zone.placeholder) if ctx.receive or ctx.report else []
        if info is None:
            print(f"Forward Email: {ctx.domain} is not on the account.")
            for r in held:
                print(f"  MX {r.content} prio={r.prio}: another mail host's; {dr.FORCE}")
            if not ctx.apply or ctx.report:
                how = "--send or --receive with --apply" if ctx.report else "--apply"
                then = (f"; without --force no {ctx.zone.label} record changes" if held and not ctx.force else
                        " and writes the DNS records it returns")
                print(f"A run with {how} adds it{then}.")
                return [], [], 1
            settings = {"plan": ctx.args.plan} if ctx.args.plan else {}
            if ctx.args.catchall is not None:
                settings["catchall"] = fc.value_of("catchall", ctx.args.catchall)
            info = fe.create_domain(ctx.domain, settings)
            print(f"Forward Email: added {ctx.domain} (plan {info.get('plan', '?')}).")
        else:
            print(f"Forward Email: {ctx.domain} is on the account (plan {info.get('plan', '?')}).")
        if info.get("plan") == FREE:
            if ctx.send:
                refuse_free(ctx.domain, added)
            print("Forward Email: the free plan does not send; only receiving is set.")
        if added and held and not ctx.force:
            print(f"{ctx.zone.label}: no change; another mail host's MX hold the domain. "
                  "Run again with --apply --force to replace them.")
            return [], [], 1
        if not info.get("zone_file"):
            raise Refusal("Forward Email returned no zone_file; the API key's user must be an admin of the domain")
        send, receive = split(canon(mail_records(parse_zone(info["zone_file"], ctx.domain)), ctx.domain))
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
