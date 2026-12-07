"""gantry's mail DNS policy, for any DNS provider and any mail service: the canon DMARC record,
the --force rule, and the sort every configure run makes of a zone against what a service wants.
What does not break is left alone; what clearly differs from what the service publishes, or from
the canon, is fixed; what is missing is created. Its one home; mail_configure.py, the service
modules and qux-aws-ses's ses_identity.py import it. The canon and each service's records are
data, in qux-dns/records/.
"""

import sys
from collections import namedtuple
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent / "qux-dns"))
import dns_records as dr  # noqa: E402

# One row of a service's records file: `uses` holds "send", "receive" or both; `repeats` is True
# when the row declares any number of records, else it declares one.
Row = namedtuple("Row", "uses record repeats")


def dmarc_canon(domain):
    """gantry's canon DMARC record for `domain` (qux-dns/records/gantry.toml): what any DMARC may
    be brought to without --force, and the only DMARC a write may hold without it (held)."""
    return dr.declared("gantry")["dmarc"].replace("{domain}", domain)


def published(service, domain):
    """The Rows of qux-dns/records/<service>.toml for `domain`, in the file's order, {domain} and
    {dmarc} filled in. A part the service issues per domain is left as the file writes it."""
    own = dr.declared(service)
    return [Row(row["for"], dr.Record("" if row["name"] == "@" else row["name"], row["type"],
                                      row["value"].replace("{dmarc}", dmarc_canon(domain)).replace("{domain}", domain),
                                      row.get("prio", 0), own.get("ttl", 3600)), row.get("repeats", False))
            for row in own["records"]]


def dmarc_tags(content):
    """A DMARC record's tags as {name: value}, tag names lowercase: the order of the tags, the
    spacing, a trailing ';' and the case of tag names do not count. A part that is not tag=value
    is kept as a name without a value, so it never matches a record without it."""
    tags = {}
    for part in content.split(";"):
        name, sep, value = part.partition("=")
        if sep or part.strip():
            tags[name.strip().lower()] = value.strip() if sep else None
    return tags


def is_dmarc_canon(content, domain):
    """True when `content` is the canon DMARC record for `domain`, compared tag by tag."""
    return dr.is_dmarc(content) and dmarc_tags(content) == dmarc_tags(dmarc_canon(domain))


# --- the --force rule -----------------------------------------------------------------


def forced(request, mx_hosts, have, domain, placeholder=dr.no_placeholder):
    """Why `request` needs --force, or "" when it does not.

    An update or delete of an apex MX that is not the provider's placeholder (`placeholder`) and
    whose host is not among `mx_hosts` (the hosts the requests want there) moves another mail
    host's mail. A DMARC record written that is not the canon (dmarc_canon), and any
    DMARC record deleted, change what receivers enforce. A create of a record the zone `have`
    already holds writes nothing. Writing the canon over any DMARC, creates, SPF appends and
    every other edit never need it.
    """
    if isinstance(request, dr.Step):
        return ""
    old, record = request.old, request.record
    real_mx = old is not None and (old.sub, old.type) == ("", "MX") and not placeholder(old)
    if request.verb != "create" and real_mx and old.content not in mx_hosts:
        return "another mail host"
    if request.verb == "delete":
        gone = old or record
        return "deletes a DMARC record" if gone.type == "TXT" and dr.is_dmarc(gone.content) else ""
    if record.type != "TXT" or not dr.is_dmarc(record.content) or is_dmarc_canon(record.content, domain):
        return ""
    if request.verb == "create" and any(r[:3] == record[:3] for r in have):
        return ""
    return f"not the DMARC canon, {dmarc_canon(domain)}"


def held(requests, have, domain, force=False, placeholder=dr.no_placeholder):
    """`requests` against the zone `have` of `domain`, with each one the --force rule names
    (forced) replaced by a CONFLICT on the record it would change, noting why and that it
    needs --force (dns_records.FORCE). With `force`, unchanged. dns_records.plan() writes
    nothing at a name holding a CONFLICT, so a held MX holds its whole name: those rows are
    shown HELD.
    """
    if force:
        return list(requests)
    wants = [r for r in requests if not isinstance(r, dr.Step) and r.verb in ("create", "update")]
    mx_hosts = {r.record.content for r in wants if (r.record.sub, r.record.type) == ("", "MX")}
    out = []
    for request in requests:
        why = forced(request, mx_hosts, have, domain, placeholder)
        if why:
            target = request.old or request.record
            out.append(dr.Step("CONFLICT", target, target.id, f"{why}; {dr.FORCE}"))
        else:
            out.append(request)
    return out


# --- the sort -------------------------------------------------------------------------


def requests(current, wanted, placeholder=dr.no_placeholder):
    """Requests that bring `current` to the `wanted` records.

    The provider's placeholders (`placeholder`) are deleted at the names `wanted` writes, and
    left alone at every other name, except the apex MX: those are touched only when apex MX are
    wanted, and then edited in place, so the apex always has MX. Every (name, type) wanted is
    held to exactly its records (dns_records.exactly: an MX host already there keeps its record,
    its priority edited). The apex TXT is the exception, because unrelated verifications live
    there: missing values are added, none removed, and an SPF record is attached to the one
    there (dns_records.spf_include: its include added, the record's `all` unchanged). A DMARC
    record wanted is the one there when their tags match (dmarc_tags), so a record written in
    another order or spacing is left as it is.
    """
    names = {record.sub for record in wanted}
    asks = [a for a in dr.parking(current, placeholder, replacing={("", "MX")}) if a.record.sub in names]
    current = [r for r in current if all(r is not a.record for a in asks)]
    groups = {}
    for record in wanted:
        groups.setdefault((record.sub, record.type), []).append(record)
    for (sub, rtype), want in groups.items():
        have = [r for r in current if r.sub == sub and r.type == rtype]
        want = [next((w._replace(content=h.content) for h in have if dr.is_dmarc(h.content)
                      and dmarc_tags(h.content) == dmarc_tags(w.content)), w)
                if rtype == "TXT" and dr.is_dmarc(w.content) else w for w in want]
        if (sub, rtype) == ("", "TXT"):
            asks += [dr.spf_include(r, have, placeholder) if dr.is_spf(r.content) else dr.Request("create", r)
                     for r in want]
        else:
            asks += dr.exactly(want, have)
    return asks


def configured(zone, current, wanted, domain, force):
    """The requests for `wanted` against `current` at the Zone, held by the --force rule: what
    a configure run plans, dry run or write."""
    return held(requests(current, wanted, zone.placeholder), current, domain, force, zone.placeholder)
