---
name: qux-mail
description: >
  A mail store and outgoing mail: search stored mail by header or a Gmail-style query,
  resolve a message-id to its stored .eml, pin the .eml of
  given message-ids so nothing can delete them, draft a message, send a draft through AWS
  SES, read and rank every DMARC report in the store, and set a domain's DNS for a mail
  service (fastmail, forwardemail) to send, receive or both, from a prompt such as "/qux-mail search --from alice@example.com",
  "/qux-mail draft" or "/qux-mail send" with what the draft is. A bare /qux-mail shows the help and asks for
  the verb. Writes dry-run first, and nothing is sent until the owner approves the draft
  that was shown. Every path comes from the consumer (a flag or an ENINE_MAIL_*
  variable); it refuses when one is unset. Use for "find the mail from <someone>", "where is
  message <id>", "file this .eml" (through wicket), "pin these messages", "draft an email", "send the draft to <someone>",
  or "set up <domain> for fastmail".
---

# Mail

One script does the work: `python3.14 ~/.claude/skills/qux-mail/mail.py`. Run it; do not read,
move or delete files in the mail store, the drafts folder or the sent log by hand. With no
arguments it prints its help, with examples.

| Verb | Does | Writes |
|---|---|---|
| `search` | finds stored mail by `--from --to --cc --bcc --subject --after --before`, or `--query` in Gmail's syntax, newest first; each term matches whole words, and `word*` a prefix | nothing |
| `resolve <message-id>` | prints the stored .eml's path | nothing |
| `pin <message-id>...` | locks each id's stored .eml immutable; `--check` reports any unlocked or missing; `--unpin <id>...` unlocks | with `--apply` |
| `draft` | with message args, builds a draft, the exact bytes SES will get, and shows it; with an ID and message args, adds an edit to that draft; with none, lists drafts and sent lines; with an ID or `ID/EDIT`, shows it | a draft, never a send |
| `send ID/EDIT` | shows that edit as it will go; with `--apply` sends it through SES, when it is the draft's newest | with `--apply` |
| `delete ID` | removes a draft and every edit | with `--apply` |
| `settle ID` | clears a draft whose send was cut off: `--not-sent`, or `--message-id` of its Bcc copy | with `--apply` |
| `dmarc` | reads every DMARC report in the store and ranks threats, then holes, then statistics; `--domain --after --before --days` | nothing |
| `configure <domain> --service S` | sets the domain's DNS for a mail service: `--send` its sending records, `--receive` its MX; with neither, a report | DNS, with `--send`/`--receive` and `--apply` |

## Paths come from the consumer

The skill holds no path and no sender. A consumer (the repo or the person that uses it) names
each one, and the skill uses only what it is given.

| Path | Flag | Variable | Used by |
|---|---|---|---|
| the mail store | `--store DIR` | `ENINE_MAIL_STORE` | `search`, `resolve`, `pin`, `dmarc`; a reply's threading |
| the sender config | `--senders FILE` | `ENINE_MAIL_SENDERS` | building a draft |
| the drafts folder | `--drafts DIR` | `ENINE_MAIL_DRAFTS` | `draft`, `send`, `delete`, `settle` |
| the sent log | `--sent FILE` | `ENINE_MAIL_SENT` | `draft` with no args, `send --apply`, `settle`; a reply's threading |
| the log | `--log FILE` | `ENINE_MAIL_LOG` | every verb: each error caught, crash and refusal |

1. Expect the variables to be set by the consumer's install, in the environment Claude Code runs in.
2. IF the prompt names a path, THEN pass it as the flag; a flag wins over its variable.
3. IF a run refuses with "needs ... pass --X or set ENINE_MAIL_X", THEN report that message to the owner.
4. Do not guess a path, search the disk for one, or set a variable yourself.

**Why:** the skill is public and works for anyone's store and senders, so it carries none of
them. A path guessed wrong reads or writes someone else's mail, so a missing one refuses.

## Choose the verb

1. IF the prompt gives no arguments, THEN run `mail.py` and show its output as the help.
2. IF the prompt names no verb, THEN ask with AskUserQuestion: `search`, `draft`, `send`, `resolve`.
3. Say in that question that Other takes `delete`, `settle`, `pin`, `dmarc` or `configure`.
4. Do not mark any option "(Recommended)".

**Why:** AskUserQuestion holds four options, so the verbs the owner uses least go under Other.
`/qux-mail-dmarc` names `dmarc` itself, `/qux-mail-draft` names `draft`, and
`/qux-mail-configure` names `configure`.

## Read: search, resolve

1. For `search`, pass the prompt's terms as the flags they name; pass free text as `--query`.
2. Pass each term as the owner gave it; a term matches whole words, so `oci` does not find "Social".
3. IF the owner asks for words that start with a term, THEN add `*` to it: `art*` finds "Arts".
4. Combine terms with `or` and `and` in any case; words side by side are ANDed.
5. IF the owner wants an exact phrase, or the word "or" or "and" itself, THEN put it in double quotes.
6. For `resolve`, run `mail.py resolve <message-id>`.
7. Show the owner what it prints. Ask nothing more: neither verb writes.
8. IF the exit code is 1, THEN say that nothing matched, or that the id is not in the store.
9. IF the exit code is 2, THEN report the refusal message; do not work around it.
10. IF the output names files that could not be read, THEN name them and their errors to the owner.
11. IF `resolve` found nothing and names such files, THEN say the message may be in one of them.

**Why:** a substring search for a short term finds it inside longer words and buries the mail
the owner wants. An address or a domain is a run of words joined by `@` and `.`, so it still
matches whole. A flag is its field's query (`--from X` is `from:(X)`), so the flags and
`--query` share one set of rules.

## Read: dmarc

1. Run `mail.py dmarc`, passing `--domain`, `--after`, `--before` or `--days` only where the prompt names them.
2. Read the whole output before writing anything; it takes about a minute on a large store.
3. Lead with the verdict: the count of recent threats and high holes, or "nothing recent, no high holes".
4. Report threats first, recent ones before old, as the output ranks them.
5. For each threat, give the domain, source IP, messages, delivered, last date, and who claimed a pass.
6. Then report every failure report, then every hole with its severity and detail.
7. Then give the statistics in at most five lines: totals, blocked attempts per domain, the busiest domains and reporters.
8. IF the output lists OTHER DMARC MAIL, THEN name those messages; the verb reads no summary email.
9. IF the output lists UNAUTHENTICATED, THEN name those senders; their reports were not reviewed.
10. IF the output lists UNREADABLE, THEN name those files: any report in them is missing from the review.
11. IF a hole is a published policy, THEN say it is as of the report date, not today's DNS.
12. IF the owner asks to fix a hole, THEN read the live record with `/qux-porkbun-domain` first.
13. Change nothing yourself: the verb is read-only, and a DNS change is the owner's.
14. IF the exit code is 2, THEN report the refusal message; do not work around it.

**Why:** the reports are the messages whose To header names a dmarc@ or dmarc+<tag>@ address, on any domain;
a report sent to any other address is not read. Anyone can send to that address, so a report is
reviewed only when the receiving server saw a DKIM pass for its From domain. A spoofer can sign a
report too, so a pass in one is a claim: it never lowers a delivered threat. A threat is a sender
that failed DMARC while using the domain and that the owner can act on: "high" when a receiver
delivered it, "low" when every message was blocked but a report says the IP passes (perhaps the
domain's own sender, turned away). Any other sender whose every message was blocked is the
policy working: it is counted as blocked in the statistics, not as a threat.
A hole whose newest evidence is over 60 days old is not reported, nor is a sender whose newest
passing mail passed DKIM: a report describes its own day, and the hole may be fixed since.
Exit 1 means a recent high threat, a recent failure report, or a high hole; exit 0
means none of these.

## Write: pin

1. Always run the command first without `--apply`, and read every row.
2. IF every row is already as asked, THEN report that and stop.
3. Show the owner every row the run would change, and every `DANGLING` or `UNRESOLVED` row.
4. Ask the owner with AskUserQuestion, in the same turn: "Apply" or "Do not apply".
5. IF the owner chooses "Apply", THEN run the same command with `--apply`.
6. IF the owner chooses anything else, THEN stop and write nothing.
7. After `--apply`, paste the final output and the exit code.
8. For `pin --check`, report every `UNLOCKED` and `DANGLING` row; `--check` writes nothing.
9. IF the output names files that could not be read or locked, THEN name each with its error.

**Why:** a pinned file cannot be deleted until it is unpinned. Invoking the skill does not approve
rows the owner has not seen.

## File an .eml

Only wicket files into the store; `mail.py` has no verb for it.

1. Run `wicket ingest --src <file> --dry-run`, which writes nothing, and show the owner what it prints.
2. IF it reports the message unrouted, THEN tell the owner that no account claims it, and stop.
3. Ask the owner with AskUserQuestion: "File it", "File it and keep the original" or "Do not file".
4. IF the owner chooses "File it", THEN run it without `--dry-run`; the original goes to the Trash.
5. IF the owner wants the original kept, THEN add `--no-delete`.
6. Paste its final output and the exit code, and name every file it did not file.
7. Do not copy a file into the store or make an account folder by hand.

**Why:** wicket knows the accounts and their aliases and records each message in its manifest. A
folder made for an address it lists as an alias makes it refuse the whole alias map.

## Draft

1. Collect what the prompt does not give: `--from` (an address at a domain in the sender config), `--to`, `--subject`, the body.
2. Ask for each missing part in a plain message, one at a time. End the turn.
3. Do not offer an address, a subject or body text the owner has not given in this session.
4. IF the owner gives the body as text, THEN write it to a UTF-8 file in the scratchpad.
5. Pass that file as `--body <file>`.
6. IF the message replies to one, THEN pass `--in-reply-to <message-id>`.
7. Run `mail.py draft` with the message args, and show the owner the whole draft it prints.
8. IF the owner wants a draft changed, THEN run `mail.py draft <ID>` with every message arg again, the changed ones included.
9. Do not edit a draft's files by hand.

**Why:** the draft is the exact bytes SES will get, so the owner reviews what will go, not a
summary. The SES profile, region and sender name come only from the sender config, and no flag
overrides them. `--bcc` adds a Bcc to the config's, and `--reply-to` replaces its Reply-To.
`list_unsubscribe` in the sender config, one plain address, gives every draft from that domain the
header `List-Unsubscribe: <mailto:ADDRESS?subject=unsubscribe>`; without it there is no such header.

## Send

1. IF the prompt gives message args and no draft, THEN run `mail.py send` with them.
2. That drafts the message and shows the new draft as a dry run; it sends nothing.
3. IF the prompt names a draft by its recipient or subject, THEN run `mail.py draft` and find its ID.
4. IF more than one draft fits, THEN ask the owner which one.
5. Run `mail.py send <ID>`, which shows the newest edit and its `ID/EDIT`, and sends nothing.
6. Show the owner the whole draft: the SES destinations, Bcc included, the headers and the text.
7. Ask the owner with AskUserQuestion, in the same turn: "Send it" or "Do not send". Name the recipient and the subject.
8. IF the owner chooses "Send it", THEN run `mail.py send <ID/EDIT> --apply` with the `ID/EDIT` that was shown.
9. Never pass `--apply` with an `ID/EDIT` the owner has not seen and approved in this session.
10. IF the refusal says an edit is newer, THEN start again at step 5; the approval was for the older text.
11. IF the owner chooses anything else, THEN stop; the draft stays for later.
12. After `--apply`, paste the final output and the exit code.
13. IF the refusal says the draft is marked `sending`, THEN follow "Settle".

**Why:** a sent mail cannot be taken back. An ID is never used twice and `--apply` takes only the
newest edit, so what goes out is the text the owner was shown. The draft is marked `sending`
before SES is called, so a retry after a crash cannot send it twice.

## Delete

1. Run `mail.py delete <ID>`, which shows the draft and deletes nothing.
2. Ask the owner with AskUserQuestion: "Delete it" or "Keep it". Name the recipient and the subject.
3. IF the owner chooses "Delete it", THEN run it again with `--apply`.

**Why:** there is no other copy of a draft.

## Settle

A draft stays marked `sending` when its send was cut off, so it may or may not have gone.

1. Look for its Bcc copy with `mail.py search`, by the draft's subject and recipient.
2. Tell the owner what you found. A copy not in the store yet does not show that it never went.
3. Ask the owner with AskUserQuestion: "It went", "It did not go" or "Leave it".
4. IF it went, THEN run `mail.py settle <ID> --message-id <the copy's Message-ID>`.
5. IF it did not go, THEN run `mail.py settle <ID> --not-sent`.
6. Show the owner the dry run, then run it again with `--apply`.
7. Never settle a draft on your own reading of the store.

**Why:** `--not-sent` makes the draft sendable again, so a wrong answer sends the mail twice.

## Configure

`mail.py configure <domain> --service fastmail|forwardemail` sets the domain's
DNS at `--dns-provider` (`porkbun`, the default) for that service. `--send` sets the records it
sends with (SPF, DKIM, Forward Email's return path, and gantry's canon DMARC); `--receive` sets the ones mail
arrives by (MX). Both may be given. With neither, the run only reports, even with `--apply`.

Before the first run, check these with the owner. A run that lacks one refuses with exit 2, or
writes records that change nothing that resolves.

- The Porkbun key has the `read` and `dns` permissions.
- The domain has API access turned on at Porkbun, per domain or for all domains.
- The domain uses Porkbun's nameservers.
- For `forwardemail`, the account is on a paid plan: Forward Email's API answers HTTP 402 on the free plan.
- A Forward Email domain on the free plan only receives: `--send` is refused.

1. Pass `--send`, `--receive` or both as the prompt asks; IF it asks neither, THEN run the report.
2. Run the dry run first, without `--apply`, and read every row.
3. IF every row is `ok`, THEN report that the domain conforms, and show the steps it prints last.
4. IF a `CONFLICT` row ends "needs --force", THEN show the owner that record and what replacing it does.
5. For an MX held that way, name the mail service that stops receiving for the domain.
6. For a DMARC held that way, show the record the zone holds beside gantry's canon, which the run writes freely.
7. IF any other row is `CONFLICT`, THEN report it; the run never removes a record of another type.
8. IF a row is `HELD`, THEN show it: it is written only once the `CONFLICT` at its name is cleared.
9. IF a row is `CREATE`, `EDIT` or `DELETE`, THEN show the owner every such row as a table.
10. IF Forward Email says the domain is not on the account, THEN tell the owner `--apply` only adds it, with `--plan` and `--catchall`, and writes no DNS.
11. After you show the rows, ask the owner with AskUserQuestion, in the same turn: "Apply" or "Do not apply".
12. IF step 4 showed a held record, THEN offer "Apply and replace (--force)", "Apply, keep them" and "Do not apply".
13. IF the owner chooses "Apply" or "Apply, keep them", THEN run the same command with `--apply`.
14. IF the owner chooses "Apply and replace (--force)", THEN run it with `--apply --force`.
15. IF the owner chooses anything else, THEN stop and write nothing.
16. After `--apply`, paste the final output and the exit code, and show the steps it prints last.
17. IF that `--apply` added the domain to Forward Email, THEN start again at step 2: the dry run now shows its DNS records.
18. IF the exit code is 2, THEN report the refusal message; do not work around it.
19. IF Forward Email's verify-records says `NOT verified` after a clean apply, THEN wait a few minutes and run the dry run again.
20. IF the owner asks to undo an apply, THEN run `python3.14 ~/.claude/skills/qux-porkbun/porkbun.py history <domain>`.
21. Then dry-run `porkbun.py restore <domain> <point> --prune` with the point taken before the apply, and ask before `--apply`.

**Why:** `--apply` changes public DNS or adds the domain to Forward Email, never both in one run:
Forward Email makes the DKIM key and the verification token when the domain is added, and invoking
the skill does not approve rows the owner has not seen. Replacing another host's MX moves where the
domain's mail arrives, so it is changed only with `--force`, after the owner has seen it. gantry
has one canon DMARC record, `v=DMARC1; p=reject; pct=100; rua=mailto:dmarc@<domain>`, whose
reports reach the dmarc@ mailbox `dmarc` reads: writing it over any DMARC needs no `--force`;
writing any other DMARC, or deleting one, does. A record holding the canon's tags in another
order or spacing is left as it is. Creating a record and adding an include to SPF need no `--force`. Porkbun's own forwarding MX and parking records
are placeholders, not another host's: they are replaced freely at the names the run writes, and
the MX only with `--receive`. Porkbun takes a restore point before the first write to a zone
each hour, so an apply can be undone.

What the run does with each record:

- A record mail does not use is left alone, even a Porkbun placeholder at a name the run does not write.
- A record that differs from what the service publishes, or from the canon DMARC, is fixed.
- An MX whose host the service lists keeps its record, and only its priority is edited.
- A record that is missing is created.
- A record Forward Email asks for that `qux-dns/records/forwardemail.toml` does not declare is refused, exit 2.

| Service | `--send` | `--receive` | Printed to do by hand |
|---|---|---|---|
| `fastmail` | `fm1`-`fm3._domainkey` CNAMEs; `include:spf.messagingengine.com` in the SPF | MX `in1-smtp` (10), `in2-smtp.messagingengine.com` (20) | add the domain and its sending identities at Fastmail |
| `forwardemail` | from Forward Email's zone file: SPF, DKIM, the return path (`fe-bounces`), the verification TXT, and gantry's canon in place of its DMARC. Its SRV and `autoconfig`/`autodiscover` CNAMEs are not written; ones already there stay | its MX, the verification TXT and any `forward-email=` TXT; then its verify-records | nothing |

A domain not on Forward Email is added by `--apply`. With `--receive` and another host's MX at
the apex, it is added and Porkbun is left untouched unless `--force` is given. An MX under
`forwardemail.net` is Forward Email's, never another host's. An SPF record
already there gets the service's include and keeps its own `all`. Porkbun's NS records are
never touched. Credentials: Porkbun's file (`--dns-account NAME` picks
`~/.config/porkbun/credentials.d/NAME`), and for Forward Email `~/.config/forwardemail/credentials`.
`--plan` and `--catchall` are Forward Email's own flags, refused with another service.

Rows: `ok` matches, `CREATE` adds, `EDIT` changes a record in place (the note shows the old
value), `DELETE` removes, `CONFLICT` is not applied, `HELD` is a write at a name holding a
`CONFLICT` and is not applied (its note says when `--force` clears it), `FAILED` was refused by
Porkbun. Exit 0 conforms, or applied and verified; 1 a dry run with changes pending, a held
change, a conflict, or not verified; 2 refused, such as `.`, `..` or a name that is not a
domain, a domain the DNS provider does not hold, or `--send` on Forward Email's free plan.

## Exit and files

Exit 0 done, nothing to do, or printed; 1 a dry run with changes pending, nothing matched, an
id not in the store, an unlocked or dangling pin, a recent delivered DMARC threat or high hole, or DNS not
as the service needs it; 2 refused.

- Every path is the consumer's, as the table under "Paths come from the consumer" says.
- The sender config holds the SES profiles. Never print, echo or paste it.
- `pin` needs the macOS user-immutable flag and refuses elsewhere.
