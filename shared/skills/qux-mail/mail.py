#!/usr/bin/env python3.14
"""Search, resolve and pin the mail in a mail store, draft and send mail through AWS SES,
and set a domain's DNS for a mail service.

Usage
  mail.py search [--from T] [--to T] [--cc T] [--bcc T] [--subject T] [--after D] [--before D]
                 [--query Q] [--account MAILBOX] [--limit N]
  mail.py resolve <message-id>
  mail.py pin <message-id>... [--check | --apply]
  mail.py pin --unpin <message-id>... [--apply]
  mail.py draft [ID] [--from A --to A --subject S --body FILE] [--cc A] [--bcc A] [--reply-to A]
                [--attach FILE] [--in-reply-to MSGID]
  mail.py send ID/EDIT [--apply]
  mail.py send --from A --to A --subject S --body FILE [...]
  mail.py delete ID [--apply]
  mail.py settle ID (--not-sent | --message-id MSGID) [--apply]
  mail.py dmarc [--domain D] [--after D] [--before D] [--days N] [--account MAILBOX]
  mail.py configure <domain> --service S [--dns-provider P] [--send] [--receive] [--apply]
                    [--force] [--dns-account NAME] [--plan P] [--catchall C]
Every verb takes --json, which prints the result as JSON instead of text, and the path flags
below that it uses, before or after the verb.

Examples
  mail.py search --from "alice or bob" --after 2026-08-01      mail from either, since 1 August
  mail.py search --query 'from:example.org subject:(dues OR invoice)'
  mail.py search --subject "art*"                                Art, Arts, Artwork; not Smart
  mail.py resolve "<abc123@mail.example.com>"                    the stored .eml for a message-id
  mail.py pin abc123@mail.example.com                            what would be locked; writes nothing
  mail.py pin abc123@mail.example.com --apply                    lock it
  mail.py pin abc123@mail.example.com --check                    exit 1 if it is unlocked or missing
  mail.py pin --unpin abc123@mail.example.com --apply            unlock it
  mail.py draft --from alice@example.org --to bob@example.net --subject Hi --body body.txt
                                                                 build a draft and show it, with its ID
  mail.py draft                                                  the drafts, and the mail sent
  mail.py draft 01a25371-1c3a-7715-8c45-9ed7cd34400a             that draft's newest edit as it will go
  mail.py draft 01a25371-1c3a-7715-8c45-9ed7cd34400a --from alice@example.org --to bob@example.net
                --subject Hi --body new.txt                      add an edit to it, the whole message
  mail.py send 01a25371-1c3a-7715-8c45-9ed7cd34400a/2            edit 2 as it will go; sends nothing
  mail.py send 01a25371-1c3a-7715-8c45-9ed7cd34400a/2 --apply    send edit 2 through SES
  mail.py delete 01a25371-1c3a-7715-8c45-9ed7cd34400a --apply    remove the draft and every edit
  mail.py settle 01a25371-1c3a-7715-8c45-9ed7cd34400a --not-sent --apply
                                                                 its send was cut off and never went
  mail.py dmarc                                                  every DMARC report: threats first
  mail.py dmarc --domain example.org --after 2026-01-01          one domain's reports since January
  mail.py configure example.org --service fastmail               report: what sending and receiving need
  mail.py configure example.org --service fastmail --send        what --apply would write to send
  mail.py configure example.org --service forwardemail --receive --apply
                                                                 add it to Forward Email, receive there

Verbs
  search   find stored mail by header flags or a Gmail-style --query, newest first; read-only.
           A term matches whole words: oci finds "OCI card", not "Social". An address or domain
           is a run of words, so alice@example.com and example.org find mail to or from them.
           A trailing * makes a prefix: art* finds "Arts". There is no substring form.
           One grammar, Gmail's: words are ANDed, or/and (any case) combine them, -word
           excludes, ( ) groups, "quotes" make a phrase or the literal word "or". A field flag
           is its field's query: --from X is from:(X), and --after D is after:D
  resolve  print the stored .eml path for a message-id; read-only
  pin      lock the stored .eml of each message-id immutable (chflags uchg) so nothing can delete
           it; add-only: --unpin is the only unlock. macOS only
  draft    with message args, build a draft, the exact bytes SES will get, and show it; with ID
           and message args, add an edit to that draft; with none, list the drafts and the sent
           lines; with ID or ID/EDIT, show it. Never sends. An ID is never used twice
  send     with ID/EDIT, show that edit as it will go; with --apply, send it through SES. --apply
           takes only ID/EDIT and only the draft's newest edit, so what goes out is what was
           shown. With message args and no ID, run draft first, then show the new draft
  delete   remove a draft and every edit; one marked sending is settled first
  settle   clear a draft marked sending, whose send was cut off: --not-sent makes it a draft
           again; --message-id, from its Bcc copy, records it in the sent log and removes it
  dmarc    read the DMARC reports in the store, the mail sent to dmarc@ or dmarc+<tag>@ that the
           receiving server saw DKIM-signed by its From domain
           (aggregate XML zipped, gzipped or bare; RFC 6591 failure reports), and rank them: threats (failed DMARC and
           delivered, or blocked though a report says it passes), holes (p=none, pct below 100, sp=none,
           senders passing on SPF alone, domains whose reports stopped), then statistics, which
           count the blocked attempts; read-only
  configure  set <domain>'s DNS at --dns-provider (porkbun, the default) for --service
           (fastmail, forwardemail): --send its sending records (SPF, DKIM),
           --receive its receiving ones (MX), or both. With neither it only reports. Writes only
           with --apply, and prints each write as it lands. Records mail does not use are left
           alone. Another mail host's MX, a DMARC other than gantry's canon
           (v=DMARC1; p=reject; pct=100; rua=mailto:dmarc@<domain>) and a DMARC delete change
           only with --force. Prints the steps at the service that only its console can do.
           A domain not on Forward Email is only added there by --apply; the next dry run shows its DNS

To file an .eml into the store: `wicket ingest --src FILE`. Only wicket writes there.

One bad message never ends a run: search, resolve, pin and dmarc skip a message that raises
anything, name it with its error, and log it (--log). A pin that cannot lock one file locks the rest.

Exit
  0  done, nothing to do, or printed
  1  changes pending (a dry run), or something wrong found: nothing matched, a message-id not
     in the store, an unlocked or dangling pin, a file pin could not lock, a recent delivered DMARC
     threat or a high-severity DMARC hole, DNS not as the service needs it, a change held
     for --force, or the service not verifying it
  2  refused: a bad argument, a path not given, a missing mail store, a missing sender config,
     a missing draft, an SES refusal, a domain the DNS provider does not hold, a provider's or
     service's refusal

Paths: none has a default. Each comes from its flag, else its environment variable; a verb
that needs one that is not given refuses and names both.
  --store DIR       ENINE_MAIL_STORE     the mail store: <account>/messages/YYYY/MM/... and wicket's
                                         <account>/manifest/
  --senders FILE    ENINE_MAIL_SENDERS   the sender config (TOML): per domain the SES profile,
                                         region, Bcc, Reply-To, List-Unsubscribe, name; --bcc
                                         adds to its Bcc, --reply-to replaces its Reply-To, no
                                         flag overrides the rest
  --drafts DIR      ENINE_MAIL_DRAFTS    the drafts folder: <ID>/<EDIT>.eml and .json
  --sent FILE       ENINE_MAIL_SENT      the sent log, one JSON line per message sent
  --log FILE        ENINE_MAIL_LOG       the log: each error caught, crash and refusal, one
                                         line each, in wicket's log format; every verb

Which verb needs which
  search, resolve, pin, dmarc    --store
  draft (no args)                --drafts --sent
  draft ID, send ID, delete      --drafts
  send ID/EDIT --apply, settle   --drafts --sent
  draft or send with message     --senders --drafts, and --sent --store with --in-reply-to
  args                           (a reply is threaded from the sent log, then the store)
  configure                      none: the credentials of the DNS provider and the service
"""

import argparse
import json
import os
import sys
from pathlib import Path

# The store, search and send code have one home each, beside this script.
sys.path.insert(0, str(Path(__file__).resolve().parent))
import mail_configure  # noqa: E402
import mail_dmarc  # noqa: E402
import mail_log  # noqa: E402
import mail_paths  # noqa: E402
import mail_search  # noqa: E402
import mail_send  # noqa: E402
import mail_store  # noqa: E402
from mail_store import Refusal  # noqa: E402

COMMAND = "python3.14 ~/.claude/skills/qux-mail/mail.py"


# --- search, resolve --------------------------------------------------------------------


def search(args, paths):
    store = paths.need("search", "store").store
    result = mail_search.search(store=store, sender=args.sender, to=args.to, cc=args.cc, bcc=args.bcc,
                                subject=args.subject, before=args.before, after=args.after,
                                query=args.query, account=args.account, limit=args.limit)
    return result, 0 if result["matched"] else 1


def print_search(result):
    for row in result["rows"]:
        when = row["date"][:16].replace("T", " ") if row["date"] else "(no date)"
        attached = f"  [{row['attachments']} attached]" if row["attachments"] else ""
        print(f"{when}  {row['account']}  {row['from']}")
        print(f"    {row['subject']}{attached}")
        print(f"    {row['path']}")
    shown = len(result["rows"])
    more = f", newest {shown} shown (--limit)" if result["matched"] > shown else ""
    print(f"{result['matched']} matched{more}; {result['scanned']} .eml scanned, "
          f"{result['unparseable']} unparseable skipped.")
    print_unreadable(result["unreadable"], found=bool(result["matched"]))


def resolve(args, paths):
    unreadable = []
    path = mail_store.resolve_many([args.message_id], paths.need("resolve", "store").store,
                                   unreadable)[args.message_id]
    result = {"message_id": args.message_id, "path": str(path) if path else None, "unreadable": unreadable}
    return result, 0 if path else 1


def print_unreadable(unreadable, found=True):
    """On stderr: each file or id that could not be read, and that it is in the log."""
    if not unreadable:
        return
    may = "" if found else ", and it may be in one"
    print(f"{len(unreadable)} could not be read{may} ({mail_log.where_logged()}):", file=sys.stderr)
    for item in unreadable:
        print(f"  {item.get('file') or item.get('attachment') or item.get('id')}  {item['error']}", file=sys.stderr)


def print_resolve(result):
    if result["path"] is None:
        print(f"not found: {result['message_id']}", file=sys.stderr)
    else:
        print(result["path"])
    print_unreadable(result["unreadable"], found=result["path"] is not None)


# --- pin --------------------------------------------------------------------------------


def pin(args, paths):
    """Lock, preview, check or unlock the stored .eml of the given message-ids."""
    if args.unpin and args.ids:
        raise Refusal("give message-ids to pin, or --unpin with the ids to unlock, not both")
    if args.check and (args.apply or args.unpin):
        raise Refusal("--check writes nothing; it takes neither --apply nor --unpin")
    if not args.unpin and not args.ids:
        raise Refusal("give the message-ids to pin, or --unpin with the ids to unlock")
    if not hasattr(os, "chflags"):
        raise Refusal("mail pin needs the macOS user-immutable flag (os.chflags); unavailable here")
    store = paths.need("pin", "store").store
    try:
        if args.unpin:
            return unpin(args.unpin, store, apply=args.apply)
        return lock(args.ids, store, check=args.check, apply=args.apply)
    except OSError as exc:
        raise Refusal(f"{exc}; unavailable here") from exc


def _each(paths, act, failed):
    """The paths `act` returned true for; one that raises is logged, listed in `failed`, and skipped."""
    done = []
    for p in paths:
        try:
            if act(p):
                done.append(p)
        except Exception as exc:  # pylint: disable=broad-exception-caught
            failed.append(mail_log.caught("file", exc, file=p))
    return done


def lock(ids, store, *, check, apply):
    """Each given id's stored file locked (`apply`), listed (a dry run) or checked.

    A file that cannot be checked or locked is skipped and listed in `unreadable`; the others
    still lock, and the exit is 1. A file the search could not read is listed too."""
    ids = list(dict.fromkeys(ids))
    unreadable = []
    hits = mail_store.resolve_many(ids, store, unreadable)
    resolved, dangling = [], []
    for mid in ids:
        hit = hits[mid]
        if hit is None:
            dangling.append(mid)
        else:
            resolved.append(hit)
    walked = len(unreadable)  # files the search skipped: they matter only to an id left dangling
    already = _each(resolved, mail_store.is_locked, unreadable)
    unlocked = [p for p in resolved if p not in already and str(p) not in {u.get("file") for u in unreadable}]
    if apply:
        unlocked = _each(unlocked, lambda p: mail_store.lock(p) or True, unreadable)
    mode = "check" if check else "pin" if apply else "dry-run"
    result = {"mode": mode, "given": len(ids), "resolved": len(resolved),
              "newly": [str(p.relative_to(store)) for p in unlocked], "already_locked": len(already),
              "dangling": dangling, "unreadable": unreadable}
    pending = bool(unlocked) and not apply
    return result, 1 if dangling or pending or len(unreadable) > walked else 0


def unpin(ids, store, *, apply):
    """Each given id's stored file unlocked (`apply`), or listed (a dry run); one that fails is
    listed in `unreadable` and the others still unlock."""
    rows, unreadable = [], []
    hits = mail_store.resolve_many(list(dict.fromkeys(ids)), store, unreadable)
    walked = len(unreadable)
    for mid, hit in hits.items():
        try:
            locked = mail_store.is_locked(hit) if hit else None
            if apply and locked:
                mail_store.unlock(hit)
        except Exception as exc:  # pylint: disable=broad-exception-caught
            unreadable.append(mail_log.caught("file", exc, file=hit))
            continue
        rows.append({"message_id": mid, "path": str(hit.relative_to(store)) if hit else None, "locked": locked})
    result = {"mode": "unpin" if apply else "unpin dry-run", "unpinned": rows,
              "unresolved": sum(1 for r in rows if r["path"] is None), "unreadable": unreadable}
    pending = any(r["locked"] for r in rows) and not apply
    return result, 1 if result["unresolved"] or pending or len(unreadable) > walked else 0


def print_pin(result):
    _print_pin(result)
    print_unreadable(result["unreadable"], found=not (result.get("dangling") or result.get("unresolved")))


def _print_pin(result):
    if result["mode"] in ("unpin", "unpin dry-run"):
        verb = "unlocked" if result["mode"] == "unpin" else "would unlock"
        for row in result["unpinned"]:
            if row["path"] is None:
                print(f"UNRESOLVED  {row['message_id']}", file=sys.stderr)
            elif row["locked"]:
                print(f"{verb}  {row['path']}")
            else:
                print(f"ok (not locked)  {row['path']}")
        if result["mode"] == "unpin dry-run" and any(row["locked"] for row in result["unpinned"]):
            print("\nDry run: nothing unlocked. Run again with --apply to unlock.")
        return

    if result["mode"] == "check":
        for rel in result["newly"]:
            print(f"UNLOCKED  {rel}")
        for mid in result["dangling"]:
            print(f"DANGLING  {mid}")
        if result["newly"] or result["dangling"]:
            print(f"\n{len(result['newly'])} unlocked, {len(result['dangling'])} dangling "
                  f"of {result['given']} message-id(s).")
            return
        print(f"OK: all {result['resolved']} .eml locked; nothing dangling.")
        return

    verb = "would lock" if result["mode"] == "dry-run" else "locked"
    for rel in result["newly"]:
        print(f"{verb}  {rel}")
    for mid in result["dangling"]:
        print(f"DANGLING  {mid}", file=sys.stderr)
    print(f"{len(result['newly'])} {verb}, {result['already_locked']} already locked, "
          f"{len(result['dangling'])} dangling of {result['given']} message-id(s).")
    if result["mode"] == "dry-run" and result["newly"]:
        print("\nDry run: nothing locked. Run again with --apply to lock.")


# --- draft, send ------------------------------------------------------------------------


def _built(verb, args, paths, draft_id=None):
    """Build a draft, or an edit of `draft_id`, from the message args. A reply (--in-reply-to) is
    threaded from the sent log and then the store, so it needs both."""
    reply = ("sent", "store") if args.in_reply_to else ()
    paths.need(verb, "senders", "drafts", *reply)
    return mail_send.build(senders=paths.senders, drafts=paths.drafts, sent=paths.sent,
                           store=paths.store, draft_id=draft_id, **_message(args))


def _message(args):
    """The message args, as mail_send.build takes them."""
    return {"sender": args.sender, "to": args.to or [], "cc": args.cc or [], "bcc": args.bcc or [],
            "reply_to": args.reply_to or [], "subject": args.subject, "body": args.body,
            "attach": args.attach or [], "in_reply_to": args.in_reply_to}


def _building(args):
    return any((args.sender, args.to, args.cc, args.bcc, args.reply_to, args.subject, args.body,
                args.attach, args.in_reply_to))


def draft(args, paths):
    """Build a draft or an edit of one from message args, list the drafts and sent lines, or show one."""
    if args.ref is None:
        if _building(args):
            return {"mode": "build", "drafts": [_built("draft", args, paths)], "sent": []}, 0
        drafts, sent = paths.need("draft", "drafts", "sent").drafts, paths.sent
        return {"mode": "list", "drafts": [mail_send.draft(drafts, i) for i in reversed(mail_send.ids(drafts))],
                "sent": list(reversed(mail_send.sent_lines(sent)))}, 0
    if _building(args):
        return {"mode": "build", "drafts": [_built("draft", args, paths, _whole(args.ref, "an edit"))], "sent": []}, 0
    draft_id, edit = mail_send.parse_ref(args.ref)
    shown = mail_send.draft(paths.need("draft", "drafts").drafts, draft_id, edit)
    return {"mode": "show", "drafts": [shown], "sent": []}, 1 if shown["problem"] else 0


def _whole(ref, what):
    """The ID in `ref`; a refusal when it names one edit, because `what` is for the whole draft."""
    draft_id, edit = mail_send.parse_ref(ref)
    if edit is not None:
        raise Refusal(f"{what} is for the whole draft: give {draft_id}, without /{edit}")
    return draft_id


def send(args, paths):
    """Show an edit as it will go, send it with --apply, or draft from message args and show it."""
    if args.ref is None:
        if args.apply:
            raise Refusal(f"--apply needs ID/EDIT, so what goes is what was shown: {COMMAND} send ID/EDIT --apply")
        if not _building(args):
            raise Refusal(f"send needs a draft, or message args to draft one; {COMMAND} draft lists the drafts")
        return {"mode": "dry-run", "drafts": [_built("send", args, paths)], "sent": []}, 1
    draft_id, edit = mail_send.parse_ref(args.ref)
    if _building(args):
        raise Refusal(f"send takes no message args with a draft; {COMMAND} draft {draft_id} adds an edit")
    if args.apply:
        if edit is None:
            raise Refusal(f"--apply needs the edit too, so what goes is what was shown: {COMMAND} send {draft_id} "
                          "shows the newest")
        paths.need("send --apply", "drafts", "sent")
        line = mail_send.apply(paths.drafts, draft_id, edit, paths.sent)
        return {"mode": "apply", "drafts": [], "sent": [line]}, 0
    shown = mail_send.draft(paths.need("send", "drafts").drafts, draft_id, edit)
    return {"mode": "dry-run", "drafts": [shown], "sent": []}, 2 if shown["problem"] else 1


def delete(args, paths):
    """Remove a draft and every edit with --apply; without it, show what would go."""
    drafts = paths.need("delete", "drafts").drafts
    shown = mail_send.delete(drafts, _whole(args.ref, "delete"), args.apply)
    return {"mode": "apply" if args.apply else "dry-run", "drafts": [shown]}, 0 if args.apply else 1


def settle(args, paths):
    """Clear a draft left `sending`: a draft again, or recorded as sent and removed."""
    paths.need("settle", "drafts", "sent")
    shown, line = mail_send.settle(paths.drafts, _whole(args.ref, "settle"), args.message_id, paths.sent, args.apply)
    return {"mode": "apply" if args.apply else "dry-run", "drafts": [shown],
            "sent": [line] if line else []}, 0 if args.apply else 1


def _print_draft(d):
    """One draft in full: where it goes, then its headers and text exactly as stored."""
    print(f"draft {d['ref']} ({d['state']})  {d['path']}")
    print(f"  SES:  profile {d['profile']}, region {d['region']}")
    print(f"  from: {d['from']}")
    for field in ("to", "cc", "bcc"):
        if d[field]:
            print(f"  {field + ':':5} {', '.join(d[field])}")
    print()
    print(d["head"])
    print()
    print(d["text"].rstrip("\n"))
    for name in d["attachments"]:
        print(f"[attachment: {name}]")


def print_draft(result):
    if result["mode"] in ("build", "show"):
        for d in result["drafts"]:
            _print_draft(d)
            if d["problem"]:
                print(f"\nWill not send draft {d['ref']}: {d['problem']}")
            else:
                print(f"\nsend it with: {COMMAND} send {d['ref']} --apply")
        return
    if not result["drafts"] and not result["sent"]:
        print("no drafts and nothing sent")
        return
    for d in result["drafts"]:
        print(f"draft {d['ref']}  {d['state']:7}  {d['subject']}  -> {', '.join(d['to'])}")
        if d["problem"]:
            print(f"          will not send: {d['problem']}")
    for line in result["sent"]:
        print(f"sent  {line['sent_at']}  {line['subject']}  -> {', '.join(line['to'])}  {line['message_id']}")


def print_send(result):
    if result["mode"] == "apply":
        for line in result["sent"]:
            print(f"sent  {line['message_id']}  {line['subject']}")
            print(f"  to {', '.join(line['to'] + line['cc'] + line['bcc'])}")
        return
    for d in result["drafts"]:
        _print_draft(d)
        if d["problem"]:
            print(f"\nWill not send draft {d['ref']}: {d['problem']}")
        else:
            print(f"\nDry run: nothing sent. Send it with: {COMMAND} send {d['ref']} --apply")



def print_delete(result):
    (d,) = result["drafts"]
    done = result["mode"] == "apply"
    print(f"{'deleted' if done else 'would delete'}  draft {d['id']}, edits included  "
          f"{d['subject']}  -> {', '.join(d['to'])}")
    if not done:
        print("\nDry run: nothing deleted. Run again with --apply to delete it.")


def print_settle(result):
    (d,) = result["drafts"]
    done = result["mode"] == "apply"
    what = (f"recorded as sent, {result['sent'][0]['message_id']}, and the draft removed" if result["sent"]
            else "not sent; a draft again")
    print(f"{'settled' if done else 'would settle'}  draft {d['ref']}  {d['subject']}  -> {', '.join(d['to'])}")
    print(f"  {what}")
    if not done:
        print("\nDry run: nothing written. Run again with --apply to settle it.")


# --- dmarc ------------------------------------------------------------------------------


def dmarc(args, paths):
    store = paths.need("dmarc", "store").store
    result = mail_dmarc.dmarc(store=store, account=args.account, domain=args.domain,
                              after=args.after, before=args.before, days=args.days)
    return result, 1 if mail_dmarc.alarming(result) else 0


def _table(header, rows, right=()):
    """A monospace table: columns as wide as their widest cell, numbers right-aligned, a dash
    rule under the header."""
    cells = [header] + [[str(c) for c in row] for row in rows]
    widths = [max(len(row[i]) for row in cells) for i in range(len(header))]

    def line(row):
        return "  ".join(c.rjust(w) if i in right else c.ljust(w)
                         for i, (c, w) in enumerate(zip(row, widths))).rstrip()

    print(line(header))
    print("-" * len(line(["-" * w for w in widths])))
    for row in cells[1:]:
        print(line(row))


def _pct(part, whole):
    return f"{100 * part / whole:.0f}%" if whole else "-"


def print_dmarc(result):
    total = result["stats"]["total"]
    span = f"{total['first']} to {total['last']}" if total["reports"] else "none"
    print(f"DMARC: {total['reports']} aggregate reports ({span}), {total['messages']} messages, "
          f"{total['failing']} failed DMARC ({_pct(total['failing'], total['messages'])}); "
          f"{len(result['failure_reports'])} failure reports. Recent means {result['recent_since']} or later "
          f"(--days {result['recent_days']}).")
    print()
    print("THREATS: senders that failed DMARC and were delivered, or were blocked though a report says they pass; recent first")
    if result["threats"]:
        _table(["Sev", "Recent", "Domain", "Source IP", "Msgs", "Delivered", "Blocked", "First", "Last",
                "Pass claimed by", "DKIM/SPF domain", "Reported by"],
               [[t["severity"], "yes" if t["recent"] else "no", t["domain"], t["source_ip"], t["messages"],
                 t["delivered"], t["quarantined"] + t["rejected"], t["first"], t["last"],
                 ", ".join(t["pass_claimed_by"]) or "-", ", ".join(t["senders"]), ", ".join(t["reporters"])]
                for t in result["threats"]], right=(4, 5, 6))
    else:
        print("none")
    print()
    print("FAILURE REPORTS: one message each, from the ruf address")
    if result["failure_reports"]:
        _table(["Recent", "Date", "Domain", "Source IP", "Failed", "Delivery", "Reported by"],
               [["yes" if f["recent"] else "no", f["date"], f["domain"], f["source_ip"],
                 f["auth_failure"], f["delivery"], f["reporter"]] for f in result["failure_reports"]])
    else:
        print("none")
    print()
    print("HOLES: what each domain publishes, and senders whose pass is fragile")
    if result["holes"]:
        _table(["Sev", "Domain", "Issue", "Detail"],
               [[h["severity"], h["domain"], h["kind"], h["detail"]] for h in result["holes"]])
    else:
        print("none")
    stats = result["stats"]
    print()
    print("BLOCKED: strangers that failed DMARC, every message quarantined or rejected (the policy working)")
    if stats["blocked"]:
        _table(["Domain", "Sources", "Msgs", "Quarantined", "Rejected", "First", "Last"],
               [[b["domain"], b["sources"], b["messages"], b["quarantined"], b["rejected"], b["first"],
                 b["last"]] for b in stats["blocked"]], right=(1, 2, 3, 4))
    else:
        print("none")
    print()
    print("BY DOMAIN")
    _table(["Domain", "Policy", "Last report", "Reports", "Msgs", "Failed", "Pass"],
           [[d["domain"], d["p"], d["last"], d["reports"], d["messages"], d["failing"],
             _pct(d["messages"] - d["failing"], d["messages"])] for d in stats["domains"]], right=(3, 4, 5, 6))
    print()
    print("BY REPORTER")
    _table(["Reporter", "Reports", "Msgs", "Failed"],
           [[r["reporter"], r["reports"], r["messages"], r["failing"]] for r in stats["reporters"]],
           right=(1, 2, 3))
    print()
    months = stats["months"][-12:]
    print(f"BY MONTH (the last {len(months)} with reports; --json has all {len(stats['months'])})")
    _table(["Month", "Reports", "Msgs", "Failed"],
           [[m["month"], m["reports"], m["messages"], m["failing"]] for m in months], right=(1, 2, 3))
    print()
    senders = stats["senders"][:10]
    print(f"TOP SENDERS (by messages; {len(senders)} of {len(stats['senders'])})")
    _table(["Domain", "DKIM/SPF domain", "Msgs", "Failed"],
           [[s["domain"], s["sender"], s["messages"], s["failing"]] for s in senders], right=(2, 3))
    if stats["unauthenticated"]:
        print()
        print("UNAUTHENTICATED: sent to a dmarc address, but the receiver saw no DKIM pass for the From "
              "domain; not reviewed")
        _table(["From", "Messages"], [[u["from"], u["messages"]] for u in stats["unauthenticated"]], right=(1,))
    if result["unreadable"]:
        print()
        print(f"UNREADABLE: skipped, so any report in them is missing above; {mail_log.where_logged()}")
        _table(["File", "Error"], [[u["file"], u["error"]] for u in result["unreadable"]])
    if result["other_dmarc_mail"]:
        print()
        print("OTHER DMARC MAIL: names DMARC but holds no report; read it yourself")
        _table(["Date", "From", "Subject"],
               [[o["date"], o["from"], o["subject"]] for o in result["other_dmarc_mail"]])
    print()
    print(f"{result['scanned']} .eml scanned, {result['candidates']} sent to a dmarc address, "
          f"{result['unauthenticated']} unauthenticated, {result['unparseable']} unparseable, "
          f"{result['duplicates']} duplicate reports skipped.")


# --- the command line -------------------------------------------------------------------

SEARCH_DESCRIPTION = (
    "Search every stored .eml, read-only, newest first. Every term matches whole words, any case: "
    "oci finds 'OCI card', not 'Social'; alice@example.com and example.org match those addresses "
    "and domains; a trailing * is a prefix, so art* finds 'Arts'. The flags and --query share one "
    "grammar, Gmail's: words are ANDed, 'or' and 'and' in any case combine them ('and' binding "
    "tighter), -word excludes, parentheses group, and double quotes make a phrase or the literal "
    'word "or". A field flag is that field\'s query: --from "alice@example.com or bob@example.net" '
    "is from:(alice@example.com or bob@example.net), and --after D is after:D. Separate flags and "
    "--query are ANDed. Dates are IST. Exit 1 when nothing matches."
)


def _search_args(p):
    p.add_argument("--from", dest="sender", metavar="TERMS", help="the From header contains TERMS")
    p.add_argument("--to", metavar="TERMS", help="the To header contains TERMS")
    p.add_argument("--cc", metavar="TERMS", help="the Cc header contains TERMS")
    p.add_argument("--bcc", "-bcc", metavar="TERMS",
                   help="the Bcc header contains TERMS; only your own sent copies carry one")
    p.add_argument("--subject", metavar="TERMS", help="the Subject header contains TERMS")
    p.add_argument("--after", metavar="DATE", help="dated DATE or later (IST); YYYY-MM-DD or YYYY/MM/DD")
    p.add_argument("--before", metavar="DATE", help="dated strictly before DATE (IST); YYYY-MM-DD or YYYY/MM/DD")
    p.add_argument("--query", metavar="Q",
                   help=("a Gmail-style query, ANDed with the flags: from: to: cc: bcc: subject: after: "
                         "before: older_than: newer_than: has:attachment filename:, words and \"phrases\" "
                         "(headers and text body), -term, or/and in any case, ( ); no in: or label:. "
                         "Terms match whole words; word* is a prefix"))
    p.add_argument("--account", action="append", metavar="MAILBOX",
                   help="search only this mailbox directory (repeatable; default every one)")
    p.add_argument("--limit", type=int, default=50, metavar="N",
                   help="show the newest N matches (default 50); the count covers all")


def _dmarc_args(p):
    p.add_argument("--domain", action="append", metavar="DOMAIN",
                   help="only reports for this published domain (repeatable; default every one)")
    p.add_argument("--after", metavar="DATE", help="reports covering DATE or later (UTC); YYYY-MM-DD")
    p.add_argument("--before", metavar="DATE", help="reports covering days strictly before DATE (UTC); YYYY-MM-DD")
    p.add_argument("--days", type=int, default=mail_dmarc.RECENT_DAYS, metavar="N",
                   help=f"a failure in the last N days is recent (default {mail_dmarc.RECENT_DAYS})")
    p.add_argument("--account", action="append", metavar="MAILBOX",
                   help="read only this mailbox directory (repeatable; default every one)")


def _message_args(p):
    p.add_argument("--from", dest="sender", metavar="ADDR",
                   help="the address to send as; its domain must be in the sender config")
    for flag, what in (("--to", "a To recipient"), ("--cc", "a Cc recipient"),
                       ("--bcc", "a Bcc recipient, besides the domain's own Bcc"),
                       ("--reply-to", "a Reply-To address, replacing the domain's default")):
        p.add_argument(flag, action="append", metavar="ADDR", help=f"{what} (repeatable)")
    p.add_argument("--subject", help="the Subject line")
    p.add_argument("--body", type=Path, metavar="FILE", help="UTF-8 text file holding the body")
    p.add_argument("--attach", action="append", type=Path, metavar="FILE", help="a file to attach (repeatable)")
    p.add_argument("--in-reply-to", metavar="MSGID",
                   help="the Message-ID this replies to; sets In-Reply-To and References")


# The path flags each verb accepts after it: those it can use (see "Which verb needs which").
VERB_PATHS = {
    "search": ("store", "log"),
    "resolve": ("store", "log"),
    "pin": ("store", "log"),
    "draft": ("senders", "drafts", "sent", "store", "log"),
    "send": ("senders", "drafts", "sent", "store", "log"),
    "delete": ("drafts", "log"),
    "settle": ("drafts", "sent", "log"),
    "dmarc": ("store", "log"),
    "configure": ("log",),
}

VERBS = {
    "search": (search, print_search),
    "resolve": (resolve, print_resolve),
    "pin": (pin, print_pin),
    "draft": (draft, print_draft),
    "send": (send, print_send),
    "delete": (delete, print_delete),
    "settle": (settle, print_settle),
    "dmarc": (dmarc, print_dmarc),
    "configure": (mail_configure.compute, mail_configure.render),
}


def parser():
    p = argparse.ArgumentParser(prog="mail.py", description=__doc__.strip(),
                                formatter_class=argparse.RawDescriptionHelpFormatter)
    mail_paths.add_flags(p, mail_paths.NAMES)
    verbs = p.add_subparsers(dest="verb", required=True)
    _search_args(verbs.add_parser("search", help="find stored mail; read-only", description=SEARCH_DESCRIPTION))
    resolve_parser = verbs.add_parser("resolve", help="the stored .eml path for a message-id; read-only")
    resolve_parser.add_argument("message_id", metavar="MESSAGE_ID", help="RFC Message-ID (with or without <>)")
    pin_parser = verbs.add_parser("pin", help="lock stored .eml immutable (a dry run without --apply)")
    pin_parser.add_argument("ids", metavar="MESSAGE_ID", nargs="*", help="the message-ids whose .eml to lock")
    pin_parser.add_argument("--check", action="store_true",
                            help="exit 1 if any given id's .eml is unlocked or missing; writes nothing")
    pin_parser.add_argument("--unpin", nargs="+", metavar="MESSAGE_ID",
                            help="unlock (chflags nouchg) these message-ids' .eml instead")
    pin_parser.add_argument("--apply", action="store_true", help="lock, or with --unpin unlock (without it, a dry run)")
    draft_parser = verbs.add_parser("draft", help="build, list or show the drafts; never sends")
    draft_parser.add_argument("ref", metavar="ID", nargs="?",
                              help="the draft to show (ID or ID/EDIT), or with message args to add an edit to (ID)")
    _message_args(draft_parser)
    send_parser = verbs.add_parser("send", help="show a draft as it will go; send it with --apply")
    send_parser.add_argument("ref", metavar="ID/EDIT", nargs="?", help="the edit to send, the draft's newest")
    _message_args(send_parser)
    send_parser.add_argument("--apply", action="store_true", help="send ID/EDIT through SES (without it, show it)")
    delete_parser = verbs.add_parser("delete", help="remove a draft and every edit (a dry run without --apply)")
    delete_parser.add_argument("ref", metavar="ID", help="the draft to remove")
    delete_parser.add_argument("--apply", action="store_true", help="remove it (without it, show what would go)")
    settle_parser = verbs.add_parser(
        "settle", help="clear a draft whose send was cut off (a dry run without --apply)")
    settle_parser.add_argument("ref", metavar="ID", help="the draft marked sending")
    outcome = settle_parser.add_mutually_exclusive_group(required=True)
    outcome.add_argument("--not-sent", action="store_true", help="it never went: make it a draft again")
    outcome.add_argument("--message-id", metavar="MSGID",
                         help="it went: the Message-ID of its Bcc copy; record it as sent and remove the draft")
    settle_parser.add_argument("--apply", action="store_true", help="settle it (without it, show what would change)")
    _dmarc_args(verbs.add_parser("dmarc", help="read and rank every DMARC report in the store; read-only"))
    mail_configure.add_arguments(verbs.add_parser(
        "configure", help="set a domain's DNS for a mail service (a report without --send or --receive)"))
    for verb, verb_parser in verbs.choices.items():
        verb_parser.add_argument("--json", action="store_true", help="print the result as JSON")
        mail_paths.add_flags(verb_parser, VERB_PATHS[verb], suppress=True)
    return p


def main(argv=None):
    """Run one verb; return its exit code. No arguments prints the help and returns 2."""
    argv = sys.argv[1:] if argv is None else argv
    if not argv:
        print(__doc__.strip())
        return 2
    args = parser().parse_args(argv)
    compute, render = VERBS[args.verb]
    paths = mail_paths.resolve(args)
    mail_log.start(args.verb, paths.log)
    try:
        try:
            result, code = compute(args, paths)
        except Refusal as err:
            mail_log.refused(2, str(err))
            print(f"refused: {err}", file=sys.stderr)
            return 2
        if args.json:
            print(json.dumps(result, indent=2, ensure_ascii=False))
        else:
            render(result)
        return code
    except Exception as exc:
        mail_log.crashed(exc)  # then Python prints the traceback, as before
        raise
    finally:
        mail_log.stop()


if __name__ == "__main__":
    sys.exit(main())
