---
name: qux-mail-configure
description: >
  Set a domain's DNS for a mail service, to send through it, to receive at it, or both:
  "/qux-mail-configure example.com --service fastmail --send", or "--service forwardemail
  --receive". Services: fastmail and forwardemail; the DNS provider is Porkbun. Without --send
  or --receive it only reports what each needs. Another mail host's MX, a DMARC record other
  than gantry's canon, and a DMARC delete change only with --force. Always dry-runs
  first and asks the owner before --apply writes. Use for "set up <domain> for fastmail",
  "add <domain> to forward email", "move <domain>'s mail to fastmail", or "is <domain>'s mail
  DNS right".
---

# qux-mail-configure

The verb is `configure`. It takes the domain, `--service`, and `--send`, `--receive`, `--force`,
`--dns-account`, `--dns-provider`, `--plan` and `--catchall`.

1. Read `~/.claude/skills/qux-mail/SKILL.md` and follow its "Configure" section.
2. Pass `--send` or `--receive` only when the prompt asks for sending or receiving; both may be given.
3. IF the prompt names neither, THEN run the report and show it.

**Why:** the procedure, the script and the help have one home, in `../qux-mail/`. This skill
fixes the verb, so the verb question is not asked.
