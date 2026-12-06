"""The Porkbun DNS provider: its API, credentials and accounts, and its own rules: the parking
and forwarding placeholders it adds, its default TTL, one record per call, the dry-run create,
the sandbox, and restore points. Its one home. The Porkbun class is a dns_records.Zone and
PROVIDER a dns_records.Provider; porkbun.py, configure_eninesites.py, ses_identity.py and
qux-mail's mail_configure.py use it. Records, plans and mail policy live in qux-dns and qux-mail.

Exit-code convention for the scripts that use it: api_client.Refusal means 2, could not decide.
"""

import re
import sys
import time
import uuid
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent / "qux-dns"))
import api_client  # noqa: E402
import dns_records as dr  # noqa: E402
from api_client import Refusal, message_of  # noqa: E402

PB_API = "https://api.porkbun.com/api/json/v3"
# Each service's keys live in that service's own file, as KEY=VALUE lines, mode 600.
PORKBUN_CREDENTIALS = Path.home() / ".config" / "porkbun" / "credentials"
# Every other Porkbun account: credentials.d/<account>, the same lines; a run picks one with --account.
PORKBUN_ACCOUNTS = Path.home() / ".config" / "porkbun" / "credentials.d"
PORKBUN_KEYS = ("PORKBUN_API_KEY", "PORKBUN_SECRET_API_KEY")
ACCOUNT_NAME = re.compile(r"[A-Za-z0-9][A-Za-z0-9._-]*")

# Porkbun's placeholders, not the owner's records, deleted wherever a skill writes: the owner wants
# nothing parked or forwarded to Porkbun (2026-11-01). A new domain gets an apex ALIAS and a
# wildcard CNAME to the parking page, and Porkbun's email forwarding adds MX to its forwarders and
# an SPF record that names only Porkbun's servers. NS records never are placeholders.
PORKBUN_PARKING = {"pixie.porkbun.com", "uixie.porkbun.com"}
PORKBUN_FORWARDING = {"fwd1.porkbun.com", "fwd2.porkbun.com"}
PORKBUN_SPF = "include:_spf.porkbun.com"  # Porkbun's forwarders, in an SPF record

TTL = 600  # Porkbun's usual minimum: a create's ttl when the request gives none

# The POSTs that change a zone. Each carries a fresh Idempotency-Key, reused only by its own
# resends, so a resend after a timeout gets Porkbun's first answer instead of writing twice.
# A read (a GET, or a read-only POST such as /domain/listAll) needs no key: repeating it is safe.
WRITES = ("/dns/create/", "/dns/edit/", "/dns/delete/", "/dns/restore/", "/dns/import/")
WAITS = (2, 5, 10)  # seconds before each resend, when Porkbun names no Retry-After
MAX_WAIT = 60  # the longest Retry-After a resend waits out
sleep = time.sleep  # the tests replace it
# A Porkbun sandbox key: same API, simulated domains and DNS, and every answer says sandbox: true.
SANDBOX_KEY = "pk1_sb_"


# --- credentials ----------------------------------------------------------------------

def porkbun_accounts():
    """The account names in PORKBUN_ACCOUNTS, sorted; a dotfile is not an account."""
    if not PORKBUN_ACCOUNTS.is_dir():
        return []
    return sorted(p.name for p in PORKBUN_ACCOUNTS.iterdir() if p.is_file() and ACCOUNT_NAME.fullmatch(p.name))


def porkbun_file(account=None):
    """The credentials file of `account`: PORKBUN_CREDENTIALS for None, else credentials.d/<account>."""
    if account is None:
        return PORKBUN_CREDENTIALS
    if not ACCOUNT_NAME.fullmatch(account):
        raise Refusal(f"--account takes letters, digits, '.', '_' and '-': {account}")
    path = PORKBUN_ACCOUNTS / account
    if not path.is_file():
        others = porkbun_accounts()
        raise Refusal(f"no Porkbun account {account}: create {path} with {' and '.join(PORKBUN_KEYS)}, "
                      f"mode 600 (accounts: {', '.join(others) if others else 'none'})")
    return path


def porkbun_credentials(account=None):
    """(key, secret) of `account`, from porkbun_file(account)."""
    creds = api_client.load_credentials({porkbun_file(account): PORKBUN_KEYS})
    return creds["PORKBUN_API_KEY"], creds["PORKBUN_SECRET_API_KEY"]



# --- HTTP -----------------------------------------------------------------------------


def transient(status, parsed):
    """True when sending the same request again can succeed: Porkbun's rate limit, a server
    error, the same write still in flight, or an error Porkbun marks retryable."""
    if status == 429 or status >= 500:
        return True
    if not isinstance(parsed, dict):
        return False
    action = parsed.get("next_action") if isinstance(parsed.get("next_action"), dict) else {}
    return parsed.get("code") == "IDEMPOTENCY_KEY_IN_USE" or action.get("retryable") is True


def retry_after(parsed, wait):
    """Porkbun's Retry-After in seconds, at most MAX_WAIT; `wait` when it names none."""
    try:
        return min(int(parsed["_retry_after"]), MAX_WAIT)
    except (KeyError, TypeError, ValueError):
        return wait


def refused(path, status, parsed, domain):
    """Porkbun's account of a refusal: the code and message, its hint, the records in the way,
    the record it suggests instead, and the request id a support ticket names."""
    if not isinstance(parsed, dict):
        return f"Porkbun {path} -> {status}: {message_of(parsed)}"
    code = parsed.get("code", "")
    text = f"Porkbun {path} -> {status} {code}: {message_of(parsed)}"
    if code == "API_ACCESS_DISABLED":
        text += f" (turn on API access for {domain} at porkbun.com > Domain Management)"
    action = parsed.get("next_action")
    if isinstance(action, dict) and action.get("hint"):
        text += f"; hint: {action['hint']}"
    blocking = parsed.get("conflictingRecords") or []
    if blocking:
        text += "; in the way: " + ", ".join(
            f"{r.get('type', '?')} {r.get('name', '?')} {r.get('content', '')}".strip() if isinstance(r, dict) else str(r)
            for r in blocking)
    merge = parsed.get("suggestedMerge")
    if merge:
        text += f"; suggested: {merge.get('content', merge) if isinstance(merge, dict) else merge}"
    if parsed.get("requestId"):
        text += f" (request {parsed['requestId']})"
    return text



# --- Porkbun --------------------------------------------------------------------------


class Porkbun:
    """One domain's zone at Porkbun: a dns_records.Zone."""

    label = "Porkbun"

    def __init__(self, key, secret, domain):
        self.auth = {"apikey": key, "secretapikey": secret}
        self.headers = {"X-API-Key": key, "X-Secret-API-Key": secret, "Accept": "application/json"}
        self.domain = domain
        self.warnings = []
        self.sandbox = key.startswith(SANDBOX_KEY)

    def call(self, method, path, body=None):
        """Porkbun's answer to one request, resent when no answer came back or Porkbun says to try
        again, at most len(WAITS) times. A write keeps its Idempotency-Key across its resends."""
        payload = None if method == "GET" else {**self.auth, **(body or {})}
        write = method == "POST" and path.startswith(WRITES)
        headers = {**self.headers, "Idempotency-Key": str(uuid.uuid4())} if write else self.headers
        for wait in (*WAITS, None):
            try:
                status, parsed = api_client.http(method, PB_API + path, headers, payload)
            except api_client.Unreachable:
                if wait is None:
                    raise
                sleep(wait)
                continue
            if wait is None or not transient(status, parsed):
                break
            sleep(retry_after(parsed, wait))
        if self.sandbox and not (isinstance(parsed, dict) and parsed.get("sandbox") is True):
            raise Refusal(f"Porkbun {path}: a sandbox key ({SANDBOX_KEY}) got an answer not marked sandbox; stopping")
        if not isinstance(parsed, dict) or parsed.get("status") != "SUCCESS":
            raise Refusal(refused(path, status, parsed, self.domain))
        for warning in parsed.get("warnings") or []:
            text = message_of(warning)
            if text not in self.warnings:
                self.warnings.append(text)
        return parsed

    def records(self):
        body = self.call("GET", f"/dns/retrieve/{self.domain}")
        return [
            dr.normalize(
                dr.Record(
                    sub=dr.to_sub(item["name"], self.domain),
                    type=item["type"].upper(),
                    content=item.get("content") or "",
                    prio=int(item.get("prio") or 0),
                    ttl=int(item.get("ttl") or 0),
                    id=str(item["id"]),
                )
            )
            for item in body.get("records", [])
        ]

    def fields(self, record):
        fields = {"name": record.sub, "type": record.type, "content": record.content, "ttl": record.ttl or TTL}
        if record.type in ("MX", "SRV"):
            fields["prio"] = record.prio
        return fields

    def create(self, record, dry_run=False):
        """Create the record; with `dry_run`, Porkbun checks it and writes nothing."""
        return self.call("POST", f"/dns/create/{self.domain}", {**self.fields(record), **({"dryRun": True} if dry_run else {})})

    def edit(self, record_id, record):
        self.call("POST", f"/dns/edit/{self.domain}/{record_id}", self.fields(record))

    def delete(self, record_id):
        self.call("POST", f"/dns/delete/{self.domain}/{record_id}")

    def preflight(self):
        body = self.call("GET", f"/dns/preflight/{self.domain}")
        return body.get("blockers") or [], body.get("warnings") or []

    def scan(self):
        """The records the domain's live nameservers answer with, from Porkbun's /dns/scan, which
        writes nothing. NS and SOA describe the delegation, not the zone, so they are left out.
        The scan may report a record twice; it is kept once (same name, type, content, prio)."""
        body = self.call("GET", f"/dns/scan/{self.domain}")
        found = []
        for item in body.get("records") or []:
            rtype = item["type"].upper()
            if rtype in ("NS", "SOA"):
                continue
            name = (item.get("name") or "").rstrip(".").lower()
            sub = "" if name == "@" else dr.to_sub(name, self.domain) if name.endswith(self.domain) else name
            record = dr.normalize(dr.Record(sub, rtype, item.get("content") or "",
                                         int(item.get("prio") or 0), int(item.get("ttl") or TTL)))
            if not any(seen[:4] == record[:4] for seen in found):
                found.append(record)
        return found


    def banner(self):
        """Say so when the key is a sandbox key, before anything else is printed."""
        if self.sandbox:
            print("SANDBOX: Porkbun's test system; nothing here changes real DNS")

    @staticmethod
    def placeholder(record):
        return placeholder(record)

    def write(self, step):
        """One CREATE, EDIT or DELETE: Porkbun takes one record per call."""
        if step.action == "DELETE":
            self.delete(step.id)
        elif step.action == "EDIT":
            self.edit(step.id, step.record)
        else:
            self.create(step.record)

    def rehearse(self, steps):
        """Send each CREATE to Porkbun with dryRun, which writes nothing, and put its verdict on the row.

        Porkbun checks against today's zone, so a create this plan clears the way for (a delete or
        an edit at the same name, which runs first) may read as failing; the row says so.
        """
        clears = {s.record.sub for s in steps if s.action in ("DELETE", "EDIT")}
        out = []
        for step in steps:
            if step.action != "CREATE":
                out.append(step)
                continue
            try:
                body = self.create(step.record, dry_run=True)
            except Refusal as err:
                verdict = f"Porkbun dry run: refuses: {err}"
            else:
                if "wouldSucceed" not in body:
                    raise Refusal(f"Porkbun answered a dry-run create without wouldSucceed, so it may have written "
                                  f"{step.record.type} {step.record.sub or '@'}; check the zone with porkbun.py domain")
                verdict = "Porkbun dry run: ok" if body["wouldSucceed"] else f"Porkbun dry run: refuses: {message_of(body)}"
            if verdict != "Porkbun dry run: ok" and step.record.sub in clears:
                verdict += " (checked against today's zone; this plan's delete or edit at the name runs first)"
            out.append(step._replace(note="; ".join(n for n in (step.note, verdict) if n)))
        return out

    def undo(self):
        """Porkbun takes a restore point before the first write to a zone each hour."""
        return (f"Undo: Porkbun saved a restore point before these writes; "
                f"porkbun.py history {self.domain} lists it, and porkbun.py restore puts it back.")


# --- names and placeholders ------------------------------------------------------------


def zone_of(account, name, label=None, flag="--account"):
    """The longest suffix of `name` that the account holds, by /domain/listAll's exact match.
    The refusal names the other accounts in credentials.d/, which `flag` can pick."""
    labels = name.split(".")
    for i in range(len(labels) - 1):
        candidate = ".".join(labels[i:])
        if account.call("POST", "/domain/listAll", {"domain": candidate}).get("domains"):
            return candidate
    others = [a for a in porkbun_accounts() if a != label]
    hint = f"; other accounts: {', '.join(others)} (pass {flag} NAME)" if others else ""
    raise Refusal(f"no domain in Porkbun account {label or 'default'} holds {name}{hint}")


def placeholder(record):
    """Why `record` is one of Porkbun's placeholders (PORKBUN_PARKING), or "" when it is not."""
    content = record.content.rstrip(".").lower()
    if record.type == "NS":
        return ""
    if content in PORKBUN_PARKING:
        return "Porkbun parking placeholder"
    if record.type == "MX" and content in PORKBUN_FORWARDING:
        return "Porkbun forwarding placeholder"
    terms = [t.lower() for t in content.split()[1:] if dr.spf_all([t]) is None]
    if record.type == "TXT" and dr.is_spf(content) and terms == [PORKBUN_SPF]:
        return "Porkbun forwarding placeholder"
    return ""


class PorkbunProvider:
    """Porkbun as mail configure opens it: a dns_records.Provider."""

    label = "Porkbun"

    @property
    def account_help(self):
        """The file --dns-account NAME reads, under ~ when it is in the home directory."""
        path = PORKBUN_ACCOUNTS / "NAME"
        return f"~/{path.relative_to(Path.home())}" if path.is_relative_to(Path.home()) else str(path)

    def credentials(self, account):
        return {porkbun_file(account): PORKBUN_KEYS}

    def zone_of(self, creds, name, account, flag):
        return zone_of(self.connect(creds, name), name, account, flag=flag)

    def connect(self, creds, domain):
        return Porkbun(creds["PORKBUN_API_KEY"], creds["PORKBUN_SECRET_API_KEY"], domain)


PROVIDER = PorkbunProvider()
