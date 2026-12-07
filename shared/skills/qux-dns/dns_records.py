"""DNS records as any provider holds them, and the plan that brings a zone to the records a run
wants. No provider is named here and no mail policy lives here: a provider plugs in as a Zone,
and its own placeholder records reach these rules only through its `placeholder` predicate.
Its one home; every provider module, every script that writes DNS, and qux-mail's configure
code import it.

The RFC rules that hold for any DNS live here: one CNAME alone at its name (RFC 1034), one SPF
record (RFC 7208) and one DMARC record (RFC 7489) per name.

The records a DNS provider or a mail service has of its own are data, not code: one file each,
records/<owner>.toml, which the owner's module reads with declared().
"""

import functools
import ipaddress
import re
import sys
import tomllib
from collections import namedtuple
from pathlib import Path
from typing import Protocol

sys.path.insert(0, str(Path(__file__).resolve().parent))
import api_client  # noqa: E402

RECORDS = Path(__file__).resolve().parent / "records"

# One DNS record: `sub` is the name without the domain ("" is the apex), `content` in one form
# (normalize: no trailing dot, TXT unquoted, SRV as "weight port target"), `id` the provider's.
# A None prio or ttl means "keep the record's" on an update and "the provider's default" on a create.
Record = namedtuple("Record", "sub type content prio ttl id", defaults=(0, 3600, None))

HOST_TYPES = {"ALIAS", "CNAME", "MX", "NS"}  # content that is one host name
# Content that is fields: the index of the field that is a host name (SRV "weight port target",
# HTTPS and SVCB "priority target params"), and the number of fields before hex data, which is any
# case and may be split by spaces (RFC 4034 5.3, RFC 6698 2.2).
HOST_FIELD = {"SRV": 2, "HTTPS": 1, "SVCB": 1}
HEX_AFTER = {"DS": 3, "SSHFP": 2, "TLSA": 3}
# The record types a zone holds here: Porkbun's list (A, MX, CNAME, ALIAS, TXT, NS, AAAA, SRV,
# TLSA, CAA, HTTPS, SVCB, SSHFP).
TYPES = HOST_TYPES | {"SRV", "A", "AAAA", "CAA", "HTTPS", "SSHFP", "SVCB", "TLSA", "TXT"}
# A name inside a domain, relative to it: labels of letters, digits, hyphens and underscores
# (_dmarc, _tcp), the first of them possibly the wildcard *.
LABEL = r"[a-z0-9_](?:[a-z0-9_-]{0,61}[a-z0-9_])?"
SUB = re.compile(rf"(?:\*|{LABEL})(?:\.{LABEL})*")
TXT_STRING = re.compile(r'"((?:[^"\\]|\\.)*)"')
TXT_STRINGS = re.compile(rf"(?:{TXT_STRING.pattern}\s*)+")  # TXT data that is quoted strings only
# An SPF record is a TXT starting with the token v=spf1 (RFC 7208 4.5); a DMARC record one starting
# v=DMARC1, case and all (RFC 7489 6.4). A name holds at most one of each.
SPF = re.compile(r"v=spf1(\s|$)", re.IGNORECASE)
DMARC = re.compile(r"v=DMARC1(;|\s|$)")
# The qualifiers of an SPF `all`: pass, neutral, softfail, fail (RFC 7208 4.6.2).
SPF_ALL = ("+", "?", "~", "-")
# The `all` an SPF record gets when it has none: the owner's default, 2026-11-01. One already set never changes.
SPF_DEFAULT_ALL = "-all"
# A domain name: two or more labels of letters, digits and inner hyphens, the last starting
# with a letter, at most 253 characters (RFC 1035 2.3.1, RFC 1123 2.1). domain() parses with it.
HOSTNAME = re.compile(r"(?=.{1,253}$)([a-z0-9]([a-z0-9-]{0,61}[a-z0-9])?\.)+[a-z][a-z0-9-]{0,62}")

# Each step: (action, record, existing id, note). Actions: ok, CREATE, EDIT, DELETE, CONFLICT,
# HELD (a write at a name holding a CONFLICT, never written), and FAILED (refused by the provider).
Step = namedtuple("Step", "action record id note", defaults=(None, ""))
CHANGES = ("CREATE", "EDIT", "DELETE")  # the actions apply() writes
FORCE = "needs --force"  # how the note of a CONFLICT that a --force flag clears ends

# One write a run asks for. `verb` is create, update or delete. `old` is the record an update
# edits or a delete removes, when the caller has read it; otherwise an update's `match`, a
# content prefix, picks it from the records of the type at the name. `note` is printed on the
# row. `every` lets a delete with no content remove several records of the type at the name;
# without it, several is a CONFLICT.
Request = namedtuple("Request", "verb record old match note every", defaults=(None, None, "", False))


def no_placeholder(record):
    """The `placeholder` of a zone with no placeholder records: none is one."""
    return ""


# --- the provider -------------------------------------------------------------------------


class Zone(Protocol):
    """One domain's zone at one DNS provider: what plan, apply and converge need of it."""

    label: str  # the provider's name, as rows and messages print it
    domain: str
    warnings: list  # what the provider warned about on a write, each once

    def banner(self) -> None:
        """Print what must be said before anything else (a test system, say); nothing else."""

    def records(self) -> list:
        """The zone's records, as normalized Records with the provider's ids."""

    def placeholder(self, record) -> str:
        """Why `record` is the provider's own placeholder (parking, forwarding), or ""."""

    def write(self, step) -> None:
        """Write one CREATE, EDIT or DELETE step; raise api_client.Refusal when refused."""

    def rehearse(self, steps) -> list:
        """`steps` with the provider's own check of each CREATE noted on it, writing nothing."""

    def preflight(self) -> tuple:
        """(blockers, warnings): the provider's check of the zone as it stands."""

    def undo(self) -> str:
        """The line that says how to undo a write just made; "" when the provider keeps no way."""


class Provider(Protocol):
    """A DNS provider as mail configure opens it: credentials, the account and the zone."""

    label: str
    account_help: str  # what --dns-account NAME names at this provider, for the help

    def credentials(self, account) -> dict:
        """{credentials file: (keys,)} for `account` (None: the default account)."""

    def zone_of(self, creds, name, account, flag) -> str:
        """The zone in the account that holds `name`; a refusal names `flag` to pick another account."""

    def connect(self, creds, domain) -> Zone:
        """The Zone of `domain`."""


# --- names ----------------------------------------------------------------------------


def domain(text):
    """`text` as a domain name: trimmed, lowercase, one trailing dot (the root) dropped.

    Refuses anything HOSTNAME does not match: empty, `.`, `..`, a single label, an address, a
    path. The one parser for a domain a run is given.
    """
    name = (text or "").strip().lower()
    name = name[:-1] if name.endswith(".") else name
    if not HOSTNAME.fullmatch(name):
        raise api_client.Refusal(f"not a domain name: {text!r}")
    return name


def to_sub(fqdn, domain):
    name = fqdn.rstrip(".").lower()
    if name == domain:
        return ""
    if name.endswith("." + domain):
        return name[: -len(domain) - 1]
    raise api_client.Refusal(f"record {fqdn} is outside the zone {domain}")


# --- records --------------------------------------------------------------------------


@functools.cache
def declared(owner):
    """records/<owner>.toml, as a dict: the records of one DNS provider, mail service or gantry
    itself. Read on first use, so a run that needs none of it never fails on it."""
    path = RECORDS / f"{owner}.toml"
    try:
        return tomllib.loads(path.read_text())
    except (OSError, ValueError) as err:
        raise api_client.Refusal(f"cannot read {path}: {err}") from err


def normalize(record):
    """Compare in one form, which is also the form written: hosts as host() gives them, alone or
    as a field, fields one space apart, hex data lowercase in one piece, a CAA tag lowercase
    (RFC 8659 4.1), addresses in their canonical text (an address that does not parse stays as
    written), and TXT without quotes when it is quoted strings only (anything else stays as
    written). Content with too few fields for its type stays as written."""
    content = record.content.strip()
    fields = content.split()
    if record.type in HOST_TYPES:
        content = host(content)
    elif record.type in HOST_FIELD and len(fields) > HOST_FIELD[record.type]:
        at = HOST_FIELD[record.type]
        fields = content.split(None, at + 1)  # HTTPS and SVCB params stay as written
        content = " ".join([*fields[:at], host(fields[at]), *fields[at + 1:]])
    elif record.type in HEX_AFTER and len(fields) > HEX_AFTER[record.type]:
        at = HEX_AFTER[record.type]
        content = " ".join([*fields[:at], "".join(fields[at:]).lower()])
    elif record.type == "CAA" and len(fields) >= 3:
        flags, tag, value = content.split(None, 2)
        content = f"{flags} {tag.lower()} {value}"
    elif record.type in ("A", "AAAA"):
        try:
            content = str(ipaddress.ip_address(content))
        except ValueError:
            pass
    elif record.type == "TXT" and TXT_STRINGS.fullmatch(content):
        content = unquote_txt(content) or content
    prio = record.prio if record.type in ("MX", "SRV") else 0
    return record._replace(content=content, prio=prio)


def host(name):
    """A host name in one form: lowercase without the trailing dot. The root "." stays, so an SRV
    record's "no service" target (RFC 2782) and an HTTPS record's "this name" target keep it."""
    return name if name == "." else name.rstrip(".").lower()


def valid(record, domain):
    """Why `record` is not a valid record of the zone `domain`, or "" when it is: a Record of a
    type in TYPES, its name inside the domain (`sub` relative to it, "" the apex), content that
    is there and normalized (normalize), and a prio and TTL that are whole numbers. The one
    definition of what crosses from a service to a DNS provider, and of what a provider's
    records() returns."""
    if not isinstance(record, Record):
        return f"not a Record: {record!r}"
    if record.type not in TYPES:
        return f"{record.type!r} is not a record type"
    if record.sub and (not SUB.fullmatch(record.sub) or record.sub == domain or record.sub.endswith("." + domain)
                       or len(record.sub) + len(domain) >= 253):
        return f"{record.sub!r} is not a name inside {domain}, relative to it"
    if not record.content:
        return f"{record.type} {record.sub or '@'} has no content"
    if not all(type(n) is int and n >= 0 for n in (record.prio, record.ttl)):
        return f"{record.type} {record.sub or '@'}: prio {record.prio!r} and ttl {record.ttl!r} are not whole numbers"
    if normalize(record) != record:
        return f"{record.type} {record.sub or '@'} {record.content!r} is not normalized"
    return ""


def unquote_txt(data):
    """TXT data as one string: quoted strings joined, escapes removed (RFC 1035 5.1)."""
    return "".join(re.sub(r"\\(.)", r"\1", s) for s in TXT_STRING.findall(data))


def parking(current, placeholder, replacing=()):
    """Delete requests for the provider's placeholders in `current` (its `placeholder`).
    A placeholder at a (sub, type) in `replacing` is left for the caller, which edits it in place
    into its own record, so the name is never empty in between (the apex MX, say)."""
    return [Request("delete", r, old=r, note=placeholder(r)) for r in current
            if placeholder(r) and (r.sub, r.type) not in replacing]


def key(record):
    return (record.content, record.prio)


def exactly(want, have):
    """Requests that leave a name and type holding exactly `want`. A match (content and prio)
    stays. A record with the same content at another prio (an MX host, say) has its prio edited,
    TTL kept. The rest of `have` is updated into the rest of `want` in place, and what is left
    over on either side is deleted or created."""
    same, edits, want, have = [], [], list(want), list(have)
    for record in list(want):
        match = next((h for h in have if key(h) == key(record)), None)
        if match:
            same.append(Request("create", record))  # ok: the identical record is there
            want.remove(record)
            have.remove(match)
    for record in list(want):
        match = next((h for h in have if h.content == record.content), None)
        if match:
            edits.append(Request("update", record._replace(ttl=match.ttl), old=match))
            want.remove(record)
            have.remove(match)
    gone = [Request("delete", old, old=old) for old in have[len(want):]]
    edits += [Request("update", record, old=old) for record, old in zip(want, have)]
    return gone + same + edits + [Request("create", record) for record in want[len(have):]]


# --- SPF and DMARC records (RFC 7208, RFC 7489) ----------------------------------------


def is_spf(content):
    return bool(SPF.match(content))


def is_dmarc(content):
    return bool(DMARC.match(content))


def spf_all(terms):
    """The qualifier of the `all` among SPF `terms`, "+" for a bare `all`; None when there is none."""
    for term in terms:
        qualifier, body = (term[0], term[1:]) if term[:1] in SPF_ALL else ("+", term)
        if body.lower() == "all":
            return qualifier
    return None


def with_all(spf):
    """The SPF record `spf`, given SPF_DEFAULT_ALL when it has no `all` and no redirect= (beside a
    redirect an `all` would void it, RFC 7208 6.1). An `all` already set never changes."""
    terms = spf.split()
    if spf_all(terms) or any(term.lower().startswith("redirect=") for term in terms):
        return spf
    return " ".join([*terms, SPF_DEFAULT_ALL])


def spf_merge(old, new, placeholder=no_placeholder):
    """The SPF record `old` with every mechanism of `new` it lacks added after v=spf1, and the
    provider's placeholder terms taken out: a term that alone would make a placeholder SPF
    record (`placeholder`). Its own `all` stays as it is; with none, it gets SPF_DEFAULT_ALL
    (with_all). `new`'s `all` is not used."""
    terms = [term for term in old.split() if not placeholder(Record("", "TXT", f"v=spf1 {term}"))]
    held = {term.lower() for term in terms}
    added = [term for term in new.split()[1:] if term.lower() not in held and spf_all([term]) is None
             and not term.lower().startswith(("redirect=", "exp="))]
    return with_all(" ".join([terms[0], *added, *terms[1:]]))


def spf_include(record, have, placeholder=no_placeholder):
    """The request that attaches the SPF `record` to the one SPF record among the TXT `have` at
    its name (spf_merge), keeping that record's TTL. With no SPF record it creates `record`, given
    SPF_DEFAULT_ALL when it has no `all`; with several it is a CONFLICT (RFC 7208 allows one). A
    placeholder SPF record is replaced, not merged."""
    spf = [h for h in have if is_spf(h.content)]
    if not spf:
        return Request("create", record._replace(content=with_all(record.content)))
    if len(spf) > 1:
        where = "the apex" if record.sub == "" else "this name"
        return Step("CONFLICT", record, note=f"{len(spf)} SPF records at {where} (RFC 7208 allows one)")
    old = spf[0]
    why = placeholder(old)
    if why:
        return Request("update", old._replace(content=with_all(record.content)), old=old,
                       note=f"replaces the {why}")
    return Request("update", old._replace(content=spf_merge(old.content, record.content, placeholder)), old=old,
                   note="merged SPF")


# --- plan and apply -------------------------------------------------------------------


def cname_like(record):
    """A CNAME, or an ALIAS below the apex, which providers serve as a CNAME: alone at its name."""
    return record.type == "CNAME" or (record.type == "ALIAS" and record.sub != "")


def clash(record, current, old=None):
    """The types at the record's name that it cannot share the name with (RFC 1034)."""
    return sorted({r.type for r in current
                   if r.sub == record.sub and r is not old and cname_like(r) != cname_like(record)})


def plan_one(request, current, placeholder=no_placeholder):
    """Steps for one request against `current`.

    create adds the record unless one with the same content (and prio, when given) exists; a
    CNAME cannot share its name. An SPF record is attached to the one at the name (spf_include),
    and a DMARC record where another is held is a CONFLICT: a name holds one of each. update
    edits `old`, or the one record of the type at the name
    whose content starts with `match`; none, or several, is a CONFLICT. delete removes `old`,
    or only the records whose content (and prio, when given) is the request's, or with no content
    the one record of the type at the name; several is a CONFLICT naming them, unless `every` is set.
    """
    want = request.record
    same = [r for r in current if r.sub == want.sub and r.type == want.type]
    filled = want._replace(prio=want.prio or 0)
    if request.verb == "delete":
        gone = [request.old] if request.old else [r for r in same if want.content in ("", r.content)
                                                  and want.prio in (None, r.prio)]
        if not request.old and not want.content and len(gone) > 1 and not request.every:
            note = f"{len(gone)} {want.type} records at this name; give the one to delete, or pass --all"
            return [Step("CONFLICT", r, r.id, note) for r in gone]
        return [Step("DELETE", r, r.id, request.note) for r in gone] or [Step("ok", filled, note="absent")]
    if request.verb == "create":
        match = next((r for r in same if r.content == want.content and want.prio in (None, r.prio)), None)
        if match:
            return [Step("ok", match, match.id, request.note)]
        if want.type == "TXT" and is_spf(want.content):
            ask = spf_include(want, same, placeholder)
            if isinstance(ask, Step):
                return [ask._replace(record=filled)]
            if ask.verb == "update":
                return plan_one(ask, current, placeholder)
            want = ask.record  # a new SPF record, given SPF_DEFAULT_ALL when it has no `all`
            filled = want._replace(prio=want.prio or 0)
        if want.type == "TXT" and is_dmarc(want.content) and any(is_dmarc(r.content) for r in same):
            return [Step("CONFLICT", filled, note="a DMARC record is here (RFC 7489 allows one); "
                                                  "update --match v=DMARC1 replaces it")]
        types = clash(want, current)
        if types:
            return [Step("CONFLICT", filled, note=f"{', '.join(types)} already at this name (RFC 1034)")]
        if cname_like(want) and same:
            return [Step("CONFLICT", filled, note=f"a name holds one {want.type}; use update")]
        return [Step("CREATE", filled, note=request.note or (f"{len(same)} other {want.type} at this name stay" if same else ""))]
    old = request.old
    if old is None:
        pick = [r for r in same if r.content.casefold().startswith((request.match or "").casefold())]
        held = f" starting {request.match}" if request.match else ""
        if not pick:
            return [Step("CONFLICT", filled, note=f"no {want.type} record{held} at this name; use create")]
        if len(pick) > 1:
            note = f"{len(pick)} {want.type} records{held} at this name; delete the extras first, or pass --match"
            return [Step("CONFLICT", r, r.id, note) for r in pick]
        old = pick[0]
    new = old._replace(type=want.type, content=want.content, prio=old.prio if want.prio is None else want.prio,
                       ttl=want.ttl or old.ttl)
    if new == old:
        return [Step("ok", old, old.id, request.note)]
    types = clash(new, current, old)
    if types:
        return [Step("CONFLICT", new, old.id, f"{', '.join(types)} already at this name (RFC 1034)")]
    was = f"was {'' if old.type == new.type else old.type + ' '}{old.content}"
    was += f" prio {old.prio}" if new.prio != old.prio else ""
    was += f" ttl {old.ttl}" if new.ttl != old.ttl else ""
    return [Step("EDIT", new, old.id, f"{request.note}; {was}" if request.note else was)]


def plan(requests, current, placeholder=no_placeholder):
    """Steps for the requests in order, each planned against the zone the earlier ones leave.

    An item that is already a Step (a caller's own CONFLICT) is passed through. A name with a
    CONFLICT gets no writes, so a delete is never applied without the record that replaces it:
    each write there is still listed, as HELD, which is never written. Its note says it needs
    --force when every CONFLICT at its name ends FORCE.
    """
    current, steps = list(current), []
    for request in requests:
        new = [request] if isinstance(request, Step) else plan_one(request, current, placeholder)
        for step in new:
            if step.action == "DELETE":
                current = [r for r in current if r.id != step.id]
            elif step.action == "EDIT":
                current = [step.record if r.id == step.id else r for r in current]
            elif step.action == "CREATE":
                current.append(step.record)
        steps += new
    conflicts = {}
    for step in steps:
        if step.action == "CONFLICT":
            conflicts.setdefault(step.record.sub, []).append(step.note)

    def hold(step):
        notes = conflicts[step.record.sub]
        why = FORCE if all(n.endswith(FORCE) for n in notes) else "a CONFLICT at this name holds it"
        return step._replace(action="HELD", note="; ".join(n for n in (step.note, f"{step.action}, {why}") if n))

    return [hold(s) if s.action in CHANGES and s.record.sub in conflicts else s for s in steps]


def apply(zone, steps):
    """Write the steps name by name, each name's deletes first, then its edits, then its creates:
    a provider refuses a record that clashes with one still present (RFC 1034).

    Each write is printed as it lands, so a run stopped part way shows what it wrote.
    A refused write is not raised. It and the rest of its name's writes come back as FAILED
    steps, so no name holds both its old and its new records; the other names go on.
    """
    failed = []
    print("\nWriting:")
    for name in dict.fromkeys(s.record.sub for s in steps):
        ordered = [s for action in CHANGES[::-1] for s in steps if s.action == action and s.record.sub == name]
        for i, step in enumerate(ordered):
            try:
                zone.write(step)
                show([step._replace(note="; ".join(n for n in (step.note, "written") if n))], zone.domain)
                sys.stdout.flush()
            except api_client.Refusal as err:
                failed.append(step._replace(action="FAILED", note=f"{step.action} refused: {err}"))
                failed += [s._replace(action="FAILED", note=f"{s.action} skipped: a write at this name was refused")
                           for s in ordered[i + 1:]]
                break
    return failed


def converge(zone, title, requests_of, write, current=None):
    """Plan `requests_of(records)` against the Zone, print it, and with `write` apply it,
    re-read and re-plan.

    Then print the provider's warnings and preflight. True when a row is not ok after the run (a
    dry run with changes pending, a conflict, a failed check), a write was refused, or preflight
    names a blocker while the run has changes to make (preflight_blocks).
    """
    zone.banner()
    current = zone.records() if current is None else current
    steps = plan(requests_of(current), current, zone.placeholder)
    changes = [s for s in steps if s.action in CHANGES]
    if changes and not write:
        steps = zone.rehearse(steps)
    print(f"{title}: {len(changes)} changes")
    show(steps, zone.domain)

    if changes and not write:
        print("\nDry run: nothing written. Run again with --apply to make these changes.")
    failed = []
    if changes and write:
        failed = apply(zone, changes)
        if failed:
            print(f"\nRefused: {len(failed)} writes, each name's writes stopping at its first refusal")
            show(failed, zone.domain)
        undo = zone.undo()
        if undo:
            print(f"\n{undo}")
        current = zone.records()
        steps = plan(requests_of(current), current, zone.placeholder)
        left = [s for s in steps if s.action != "ok"]
        print(f"\nAfter apply: {len(left)} rows not ok")
        show(left, zone.domain)
    drift = any(s.action != "ok" for s in steps)

    for warning in zone.warnings:
        print(f"\n{zone.label} warning: {warning}")
    return preflight_blocks(zone, bool(changes)) or drift or bool(failed)


def preflight_blocks(zone, pending):
    """Print the provider's preflight. True when it names a blocker and the run has changes to
    make (`pending`): a zone that already conforms is not drift, whatever the zone's state
    (DNSSEC on, say) would block."""
    blockers, warnings = zone.preflight()
    print(f"\n{zone.label} preflight: blockers={blockers or 'none'} warnings={warnings or 'none'}")
    return bool(blockers) and pending


def show(steps, domain):
    for step in steps:
        r = step.record
        name = f"{r.sub}.{domain}" if r.sub else domain
        prio = f" prio={r.prio}" if r.type in ("MX", "SRV") else ""
        content = r.content if len(r.content) <= 70 else r.content[:67] + "..."
        note = f"  [{step.note}]" if step.note else ""
        print(f"  {step.action:<8} {r.type:<5} {name:<38} {content}{prio}{note}")
