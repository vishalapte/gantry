"""mail.py configure: set a domain's DNS for a mail service, to send through it, to receive at
it, or both. A run with neither --send nor --receive only reports.

--service picks one module from SERVICES and --dns-provider one from PROVIDERS, apart: every
pair runs with no row of its own, so n providers and m services are n + m modules. A service
says what records it wants (dns_records.Record) and never imports a provider; a provider reads
and writes a zone (dns_records.Zone) and knows nothing of mail. gantry's mail policy, which joins
the two, is mail_dns.py.

The standard checks run first, in this order, the same for every service and provider:

1. The service and the DNS provider are known ones: argparse refuses any other as it parses.
2. The domain is parsed once, by dns_records.domain(): empty, `.`, `..` and anything that is
   not a host name are refused.
3. No flag is given that only another service reads.
4. Every credential the run needs is read: the provider's and the service's, before any call.
5. The provider holds the domain as a zone of its own (Provider.zone_of); a name inside another
   zone is refused.
6. The zone's current records are read.

Then the service says what the domain needs (mail_fastmail.py, mail_forwardemail.py); a record
it asks for that is not valid (dns_records.valid) is refused before any plan. mail_dns.configured() sorts the zone against it: what mail does not use is left alone, what
differs is fixed, what is missing is created, and what only --force may change is held.
dns_records.converge() dry-runs it, or with --apply writes, printing each write as it lands,
and re-reads it.

Exit 0 conforms, or applied and verified; 1 drift, held changes, or not verified; 2 refused.
"""

import contextlib
import io
import sys
from collections import namedtuple
from pathlib import Path
from typing import Protocol

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE.parent / "qux-dns"))
import api_client  # noqa: E402
import dns_records as dr  # noqa: E402

sys.path.insert(0, str(HERE.parent / "qux-porkbun"))
import porkbun_client  # noqa: E402

import mail_dns  # noqa: E402
import mail_fastmail  # noqa: E402
import mail_forwardemail  # noqa: E402
from mail_store import Refusal  # noqa: E402

# What the service code sees: the arguments, the parsed domain, the credentials, the provider's
# Zone and its current records, and the run's scope.
Context = namedtuple("Context", "args domain creds zone current send receive report apply force")


class Service(Protocol):
    """What a service module's SERVICE provides. Records are dns_records.Record."""

    label: str  # its name, as the run prints it
    flags: dict  # its own flags, {"--flag": argparse keyword arguments}; refused with another service

    def credentials(self) -> dict:
        """{credentials file: (keys,)} the service reads, besides the provider's; {} for none."""

    def prepare(self, ctx: Context) -> tuple:
        """(send records, receive records, stop): stop is the exit code when the run ends here
        (the records are then unused), else None. It may read ctx.current and ask ctx.zone
        which records are placeholders; it never writes. Raises api_client.Refusal to refuse (2)."""

    def by_hand(self, domain: str, send: bool, receive: bool) -> list:
        """The lines to print last: steps at the service that its API cannot do; [] for none."""

    def after(self, ctx: Context) -> bool:
        """Runs after the DNS: True when the service finds the domain not ready (exit 1)."""


# One row per service and one per DNS provider (a dns_records.Provider); the first provider is
# the default.
SERVICES: dict[str, Service] = {
    "fastmail": mail_fastmail.SERVICE,
    "forwardemail": mail_forwardemail.SERVICE,
}
PROVIDERS: dict[str, dr.Provider] = {
    "porkbun": porkbun_client.PROVIDER,
}


def owners():
    """Each service's own flag, and the service that reads it."""
    return {flag: name for name, service in SERVICES.items() for flag in service.flags}


def dest(flag):
    return flag.lstrip("-").replace("-", "_")


def checks(args):
    """The standard checks, in the module docstring's order: (Service, Provider, Context)."""
    domain = dr.domain(args.domain)
    service, provider = SERVICES[args.service], PROVIDERS[args.dns_provider]
    for flag, owner in owners().items():
        if getattr(args, dest(flag)) is not None and flag not in service.flags:
            raise api_client.Refusal(f"{flag} is read only with --service {owner}")
    creds = api_client.load_credentials({**provider.credentials(args.dns_account), **service.credentials()})
    zone_name = provider.zone_of(creds, domain, args.dns_account, "--dns-account")
    if zone_name != domain:
        raise api_client.Refusal(f"{domain} is a name in the zone {zone_name}; configure takes the zone itself")
    zone = provider.connect(creds, domain)
    current = zone.records()
    report = not (args.send or args.receive)
    return service, provider, Context(args, domain, creds, zone, current, args.send, args.receive, report,
                                      args.apply and not report, args.force)


def report(ctx, wanted, title):
    """Plan sending and receiving apart, show both, write nothing. True when either drifts, or
    the provider's preflight names a blocker and there are changes to make (dns_records.preflight_blocks)."""
    ctx.zone.banner()
    drift = pending = False
    for direction, records in zip(("send", "receive"), wanted):
        steps = dr.plan(mail_dns.configured(ctx.zone, ctx.current, records, ctx.domain, ctx.force), ctx.current,
                        ctx.zone.placeholder)
        left = [s for s in steps if s.action != "ok"]
        print(f"{title}, to {direction}: {f'{len(left)} rows not ok' if left else 'conforms'}")
        dr.show(steps, ctx.domain)
        drift = drift or bool(left)
        pending = pending or any(s.action in dr.CHANGES for s in steps)
    print("\nReport only: nothing written. --send, --receive or both, with --apply, write.")
    return dr.preflight_blocks(ctx.zone, pending) or drift


def configure(args):
    """Run the standard checks, then the service's code; return the exit code."""
    service, provider, ctx = checks(args)
    sends, receives, stop = service.prepare(ctx)
    if stop is not None:
        return stop
    for record in [*sends, *receives]:
        why = dr.valid(record, ctx.domain)
        if why:
            raise api_client.Refusal(f"{service.label} asked for a record that is not valid: {why}")
    title = f"{provider.label} DNS for {service.label} at {ctx.domain}"
    if ctx.report:
        drift = report(ctx, (sends, receives), title)
    else:
        records = list(dict.fromkeys((sends if ctx.send else []) + (receives if ctx.receive else [])))
        scope = " and ".join(d for d, on in (("send", ctx.send), ("receive", ctx.receive)) if on)
        drift = dr.converge(ctx.zone, f"{title}, to {scope}",
                            lambda current: mail_dns.configured(ctx.zone, current, records, ctx.domain, ctx.force),
                            ctx.apply, ctx.current)
    drift = service.after(ctx) or drift
    steps = service.by_hand(ctx.domain, ctx.send or ctx.report, ctx.receive or ctx.report)
    if steps:
        print("\n" + "\n".join(steps))
    return 1 if drift else 0


def compute(args, paths):
    """mail.py's verb: (result, exit code). Without --json the run prints as it goes, so a run
    stopped part way has shown what it wrote. With --json its text is captured into the
    result's `output`; a refusal prints what was said before it. A refusal is raised as
    mail.py's Refusal (exit 2)."""
    out = io.StringIO()
    try:
        with contextlib.redirect_stdout(out) if args.json else contextlib.nullcontext():
            code = configure(args)
    except api_client.Refusal as err:
        sys.stdout.write(out.getvalue())
        raise Refusal(str(err)) from err
    result = {"domain": args.domain, "service": args.service, "dns_provider": args.dns_provider,
              "send": args.send, "receive": args.receive, "apply": args.apply, "force": args.force,
              "exit": code, "output": out.getvalue() if args.json else None}
    return result, code


def render(result):
    """Nothing: without --json the run printed as it went."""


def add_arguments(p):
    """configure's arguments, on its parser in mail.py: the shared ones, then each service's own."""
    default = next(iter(PROVIDERS))
    p.add_argument("domain", help="the domain, as its DNS provider holds it (example.com)")
    p.add_argument("--service", required=True, choices=tuple(SERVICES), help="the mail service")
    p.add_argument("--dns-provider", default=default, choices=tuple(PROVIDERS),
                   help=f"where the domain's DNS is (default {default})")
    p.add_argument("--send", action="store_true", help="set the records the service sends with (SPF, DKIM, ...)")
    p.add_argument("--receive", action="store_true", help="set the records mail arrives by (MX, ...)")
    p.add_argument("--apply", action="store_true",
                   help="write, with --send or --receive (without it, a dry run that writes nothing)")
    p.add_argument("--force", action="store_true",
                   help="also replace another mail host's MX, write a DMARC other than gantry's canon, or delete one; ask the owner first")
    accounts = "; ".join(f"{name}: {provider.account_help}" for name, provider in PROVIDERS.items())
    p.add_argument("--dns-account", metavar="NAME",
                   help=f"the DNS provider's account, by the name of its credentials file "
                        f"({accounts}; default: its credentials file)")
    for service in SERVICES.values():
        for flag, kwargs in service.flags.items():
            p.add_argument(flag, **kwargs)
