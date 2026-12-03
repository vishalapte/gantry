# Changelog

All notable changes to this configuration are recorded here, in the style of
[Keep a Changelog](https://keepachangelog.com). The version lives in `VERSION`.

## [Unreleased]

### Fixed
- **The shell-command guard runs only what an allow rule names.** An allow glob's `*` matched
  any words, so an allowed tool's options, or words between `git -C <dir>` and `commit`, ran
  without asking. The matcher now reads `git -C <dir> <subcommand>` as `git <subcommand>`;
  `find` with `-delete`, `-exec`, `-ok`, `-fprint` or `-fls`, `pylint --init-hook`, `--output`
  on `git diff` and `git log`, and any git config override ask; `git commit *`, `git diff *`,
  `git log *` and `git status *` gained the space that keeps them off other subcommands.
- **The guard treats text the shell expands as unreadable.** A `$` expansion or a brace
  expansion is no longer matched as written; such a command asks, or is denied when a deny glob
  appears in it. `--no-verify` is denied in every shorter spelling git accepts, and
  `git send-pack` is denied.
- **qux-mail `ingest` files every message inside the store.** The account folder comes from
  the message's own recipient headers; anything but a plain `local@domain` now files under
  `unknown/`, and a write that would land outside the store is refused.
- **linux-create-user writes inside an account's home as that account.** `.ssh`,
  `authorized_keys` and the ssh config are created and appended through `sudo -u <name>`, and
  root no longer chowns them, so nothing the account placed in its home can steer a root write.
  An account that cannot write its own home now fails the apply instead.
- **qux-mail-dmarc reads reports sent to dmarc+tag@.** A report whose To header names a
  `dmarc+<tag>@` address, such as `dmarc+gfinfra@enine.com`, is read like one sent to `dmarc@`;
  before, only the bare local part `dmarc` matched, and every plus-tagged report was skipped.

## 0.25.0 - 2026-11-27

### Changed
- **A commit runs without asking; an amend asks.** `git commit` and `git -C <dir> commit` are
  allowed. `--amend`, and each shorter spelling git accepts (`--am`, `--ame`, `--amen`), asks,
  because it rewrites a commit the owner may have read. `-n` and `--no-verify` stay denied.
- **An agent never pushes.** A push is denied in every spelling the rules can read
  (`git -C`, `git -c`, `env`, `bash -c`), with `gh repo sync`, replacing the 14 narrower push
  rules. The pre-push hook, which runs only for an agent's commands, refuses every push the
  rules miss, such as a git alias or a script. Its org-list and remote-delete checks stay in
  place, not reached; lifting the block is deleting two lines at the top of the hook. A
  command whose text names a push (a grep for one, say) is denied too.
- **A `gh api` call that can write is denied.** One with a method (`-X`, `--method`), a field
  (`-f`, `-F`, `--field`, `--raw-field`) or a body (`--input`), and every `gh api graphql`:
  each can write a branch with no push. A read still asks.

## 0.24.1 - 2026-11-22

### Fixed
- **`/qux-mail-dmarc` judges a domain's published policy by what most reporters say.** Each
  reporter counts once, with its newest report inside the 60-day quiet window; a tie goes to the
  newest report, and each hole names its support ("per 2 of 3 reporters"). It had judged the
  policy on the single newest report, so one reporter that writes `sp=none` for a record with no
  `sp` tag raised a false subdomain hole whenever its report came last. A fixed policy now stays
  listed until most reporters have reported since the fix.

## 0.24.0 - 2026-11-19

### Added
- **`/qux-mail-draft` writes a message, subject and body included.** Given the From, the To
  and what the message is for, it writes the body from facts the owner gave or a stored
  message holds. Task mail (a claim, a cancellation, a refund, a setup) gets the subject
  `<reference>: <VERB> ...` and the ask first in the body. A recipient with a person record
  under `~/.delphi/data/people/` gets the tone and form of address that record states; nothing
  is inferred from a name. It drafts and never sends; sending stays `/qux-mail send N`. Plain
  `/qux-mail draft` still takes the subject and body as given.

## 0.23.1 - 2026-11-14

### Fixed
- **`/qux-porkbun-eninesites` points domains at `sites.eninesites.com` by default**, a host
  with only an address record. Porkbun answers an apex `ALIAS` with every record type its target
  holds, so pointing at `eninesites.com` published its MX and SPF on every customer domain.

## 0.23.0 - 2026-11-14

### Changed
- **qux-mail-dmarc, renamed from enine-mail-dmarc, reads the mail sent to dmarc@.** A report
  is a message whose To header names a dmarc@ address, on any domain; the guess from subject,
  sender and content type is gone. On the store of 2026-11-14 that is 97 reports: it finds
  JCOM's, whose ISO-2022-JP subjects the guess missed (3), and drops 40 sent to security@ and
  other addresses, the newest from 2025-12-07.
- **qux-mail-dmarc counts blocked attempts in the statistics, not as threats.** A source that
  never passed and whose every message was quarantined or rejected is the policy working, so it
  is a BLOCKED table per domain (sources, messages, quarantined, rejected, first, last), in
  `--json` as `stats.blocked`. THREATS keeps what the owner can act on: `high` (delivered) and
  `low` (the domain's own sender failing). Exit 1 needs a recent `high` threat, a recent failure
  report or a high hole. On the store of 2026-11-14 the 27 recent failures were all blocked, so
  the run exits 0.

## 0.22.0 - 2026-11-14

### Changed
- **qux-mail reads and files wicket's `messages/` layout** (ADR-MAIL, 2026-11-14):
  `<account>/messages/YYYY/MM/<stem>.eml`, where the stem hashes Message-ID, Date and From the
  same way wicket does, so a tracked and a harvested copy are one file. search, resolve, pin,
  ingest and dmarc read it; ingest files there, read-only, and never over an existing file.
  An account still on `archive/` is refused with "run `wicket migrate` first".
- **The `enine-` skills are `qux-` skills**: `qux-mail`, `qux-aws-ses`, `qux-forwardemail`,
  `qux-porkbun` and its eight `qux-porkbun-*` verbs, under a prefix whose domain the owner holds
  (qux.dev). `./install` leaves the old `enine-*` directories in `~/.claude/skills/` and
  `~/.agents/skills/`.
- **A dot-dir in the store is not an account.** wicket's `.backup-*`, `.deleted-*` and
  `.duplicates*` folders and `.git` are never searched, resolved into or refused, as wicket
  itself skips them.

## 0.21.1 - 2026-11-10

### Fixed
- **`./install` announces each listed install before that install's output**, also when its
  output goes to a pipe or a file, where the announcement used to come after.

## 0.21.0 - 2026-11-09

### Changed
- **A merge commit is refused only where history must stay linear**: `main`, `master`, a
  detached HEAD, and a branch GitHub's rules hold to linear history (a failed lookup refuses).
  Every other branch takes merge commits, so a scratch repo's `left`/`right` merge passes.

## 0.20.0 - 2026-11-09

### Added
- **`~/.gantry/installs`**: `./install` runs each install listed there, one path per line,
  after its own, in order, stopping at the first that fails; `--dry-run` is passed through.

### Changed
- **Python 3.14.** Every script's shebang, the skills' commands and the pre-push hook name
  `python3.14`; Python 3.15 breaks pylint 4.0.9. `omarchy-display-sizing` keeps `python3`.

## 0.19.0 - 2026-11-09

### Changed
- **Breaking: the repo is gantry, and installs into Claude Code, Codex and Pi.** `dot-claude/`
  is split: `shared/` (AGENTS.md, skills, git hooks, `permissions.json`, `env.json`, the
  matcher and guard) and `claude/` (settings, keybindings, status line, commands, the
  compound-command hook); `codex/` and `pi/` hold each harness's piece. `./install` is now
  Python and writes `~/.gantry`, `~/.agents/skills`, `~/.claude`, `~/.codex` and `~/.pi/agent`.
  `~/.claude/skills/<name>` and `~/.claude/git-hooks` become links, so existing paths resolve.
  Backups go to `~/.gantry/backups/`. The no-clone download now runs `./install`.
- **The shell-command rules moved to `shared/permissions.json`** and the env to
  `shared/env.json`; `settings.json` is rendered from them. `core.hooksPath` is now
  `~/.gantry/git-hooks`.

### Added
- **Codex:** `workspace-write` sandbox with `on-request` approvals, a PreToolUse hook
  (`guard.py --codex`) that blocks what `deny` names, the env through
  `shell_environment_policy.set`, and `AGENTS.md`.
- **Pi:** the `gantry-guard` extension (deny blocks, allow runs, anything else asks; blocks
  when it cannot ask), the env, and `AGENTS.md`.

## 0.18.1 - 2026-11-07

### Fixed
- **`./install` skips `__pycache__`**, so a test run in the checkout no longer adds bytecode
  to `~/.claude` or to the dry run's list.

## 0.18.0 - 2026-11-07

### Added
- **`./install --agent NAME`** puts the agent's name in place of `<agent>` in `settings.json`,
  which now sets the `ENINE_MAIL_*` paths. Without `--agent`, it asks at a terminal and refuses
  anywhere else, so `./install` alone in a script now exits 2.

## 0.17.0 - 2026-11-07

### Added
- **`/enine-forwardemail`** (`forwardemail.py`) creates, updates and deletes Forward Email
  domains and aliases, and reads them with `list` and `domain <domain>`. Values go in as
  `--set K=V`, one API field each; an alias takes its recipients as arguments, which an
  update puts in place of its list. A dry run by default; `--apply` writes and reads back.
  `/enine-porkbun-forwardemail` uses its Forward Email client.

## 0.16.0 - 2026-11-07

### Added
- **`mail.py dmarc` and `/enine-mail-dmarc`** read every DMARC report in the mail store and
  rank them: threats (sources that failed DMARC, recent and delivered first), RFC 6591 failure
  reports, holes (`p=none`, `pct` below 100, `sp=none`, senders passing on SPF alone, domains
  whose reports stopped; only with recent evidence), then statistics by domain, reporter, month
  and sender. Reports are screened by header, not by address, since a domain's `rua` address
  changes over time; a zip is read as a zip even when labelled gzip, as Mimecast labels it.
  Read-only; exit 1 on a recent threat or a high hole.

## 0.15.0 - 2026-11-07

### Changed
- **`/enine-aws-ses` reads the Porkbun zone before it prints anything, and confirms a domain
  already set up.** Each record SES needs (the DKIM CNAMEs as one set, the MAIL FROM MX and
  SPF, DMARC) gets one row: `CONFIRM` when the zone holds it as provided, `CREATE` when it is
  absent, `PROMPT` when it differs, `ERROR` when it is absent and nothing provides it. Without
  DKIM tokens, the three the zone holds in AWS form are confirmed; all rows `CONFIRM` print
  `CONFIRMED: <domain>`. A `PROMPT` defaults to doing nothing; its update deletes the zone's
  record and creates the provided one, so a record is no longer merged or added beside one that
  differs. The skill no longer looks for old DKIM records.
- **`ses_identity.py --apply` adds a domain the sender config does not list**, with `mail_from`,
  `# sends_for = []`, and the profile line commented out, holding the profile most listed
  domains use. With no sender config set, or no file at its path, nothing is added; a listed
  domain is flagged and its entry is never changed. The skill adds the domain this way after it
  creates records.
- **The README** describes each area in its own section: install, settings and
  guardrails, DNS at Porkbun, the domain setups, AWS SES, mail, hosts and desktops,
  commands and tests. Each service names where its credentials live, and mail names its
  environment variables, store layout, owner-address file and sender config.

### Removed
- **`ses_identity.py --mx`, `--spf` and `--sender-profile`.** SES takes bounces only at
  `feedback-smtp.<region>.amazonses.com` and needs `include:amazonses.com` at the MAIL FROM
  name, so neither had another valid value; the sender config's profile line is edited there.

## 0.14.0 - 2026-11-02

### Added
- **`mail_eml.get_body(msg, type="text")`** returns a message's body as plain text, or as HTML
  with `type="html"`, picked as email's own `get_body` picks it, attachments skipped; `""` when
  there is none. `type="json"` returns every text part as a JSON list of
  `{"type", "content", "attachment", "filename", "depth"}`; `depth` counts the attached
  messages a part sits in. A test keeps `mail_eml`'s reading functions importable by name.

## 0.13.0 - 2026-11-01

### Added
- **`/enine-mail` and `skills/enine-mail/mail.py`** search, resolve, file and pin mail in a mail
  store, and draft and send mail through AWS SES:
  - `search` takes header flags and a Gmail-style `--query` under one grammar (`--from X` is
    `from:(X)`; `and` and `or` in any case). A term matches whole words; `word*` is a prefix.
    `filename:` reads only the files whose attachment headers can hold the term, and a subject
    search skips the files wicket's manifest rules out.
  - `resolve` and `pin` look a Message-ID up in wicket's manifest, then in each file's own
    header. `pin` takes the message-ids to lock.
  - `ingest` files a `.eml` byte for byte, and reports `exists` for a message already stored
    under any name.
  - `draft` builds, lists and shows drafts; `send N` shows draft N and `send N --apply` sends
    it with the draft's own From. SES sets the Date when it sends.
  - `ingest`, `pin` and `send` are dry runs until `--apply`.
  - The mail store, the owner-address file, the sender config, the drafts folder and the sent
    log each come from a flag (`--store`, `--identity`, `--senders`, `--drafts`, `--sent`) or an
    environment variable (`ENINE_MAIL_STORE`, `ENINE_MAIL_IDENTITY`, `ENINE_MAIL_SENDERS`,
    `ENINE_MAIL_DRAFTS`, `ENINE_MAIL_SENT`), the flag winning. None has a default; a verb that
    needs one that is not given refuses and names both. The display name comes from the
    sender config.

## 0.12.0 - 2026-11-01

### Added
- **`/enine-aws-ses` and `skills/enine-aws-ses/ses_identity.py <domain>`.** With `--profile`,
  it creates the SES identity, or sets it to 2048-bit Easy DKIM and MAIL FROM
  `hermes.<domain>`; without one it skips SES and says so. It prints the six Porkbun records
  SES needs (three DKIM CNAMEs, the MAIL FROM MX and SPF, DMARC) as `porkbun.py create`
  commands. Region and MAIL FROM follow the sender config (`--senders FILE` or
  `ENINE_MAIL_SENDERS`, no default); `--sender-profile` adds the domain there.

## 0.11.0 - 2026-11-01

### Added
- **`skills/enine-porkbun/` (`/enine-porkbun`) creates, updates and deletes Porkbun DNS
  records and reads the account.** `porkbun.py create|update|delete <TYPE> <name> [target]`
  finds the domain a name belongs to, dry-runs by default, and with `--apply` writes, re-reads
  the zone and runs Porkbun's preflight. `list` prints the account's domains, one row per name
  with its TLDs; `domain` prints the records at a name and under it. `update --match PREFIX`
  edits only the record whose value starts with PREFIX. `delete` with no target removes the
  one record of the type at the name; several is a `CONFLICT` unless `--all` is given.
  `/enine-porkbun-create`, `-update`, `-delete`, `-list` and `-domain` are the same skill with
  the verb fixed; all six follow `skills/enine-porkbun/PROCEDURE.md`.
- **A name holds one SPF and one DMARC record.** `create` of an SPF record attaches it to the
  one at the name: its missing terms are added, the record's `all` stays as set, and a record
  without one gets `-all` unless it uses `redirect=`. `create` of a DMARC record where another
  is held is a `CONFLICT` that `update --match v=DMARC1` replaces.
- **`porkbun.py capture <domain>`** copies the records a domain's live nameservers publish
  into Porkbun's zone, from Porkbun's scan. A scan cannot list a zone, so a name nobody
  guesses is not found.
- **`porkbun.py history`, `restore` and `check`.** `history` lists the zone's restore points;
  `restore <domain> <point>` puts one back (`--prune` also deletes what was added since),
  showing Porkbun's diff and dry run first and printing the command that undoes it. `check
  <domain> --intent move-nameservers|transfer-out|enable-dnssec` prints Porkbun's preflight.
- **`skills/enine-porkbun-fastmail/` (`/enine-porkbun-fastmail`) sets a domain's DNS for
  Fastmail:** the `fm1`, `fm2` and `fm3._domainkey` CNAMEs and Fastmail's include in the SPF
  record; `--mx` also edits the apex MX into Fastmail's two. It prints the steps left at
  Fastmail.
- **`--account NAME`** selects another Porkbun account, whose keys are in
  `~/.config/porkbun/credentials.d/NAME`; `~/.config/porkbun/credentials` is the default.
- **One plan in `skills/enine-porkbun/porkbun_client.py` writes for every Porkbun skill.** It
  writes name by name, each name's deletes first; a name holding a `CONFLICT` gets no writes;
  a refused write stops only its own name and is printed as `FAILED` with Porkbun's code,
  hint, the records in the way and request id. Every write carries an `Idempotency-Key`, and
  a write or read that meets a rate limit, a server error or no answer is resent up to three
  times. A dry run sends each planned create to Porkbun with `dryRun: true` and shows its
  verdict on the row.
- **Porkbun's placeholders are deleted wherever a skill writes:** records pointing at its
  parking hosts (`pixie.porkbun.com`, `uixie.porkbun.com`), MX to its forwarders
  (`fwd1`, `fwd2.porkbun.com`) and an SPF record naming only `include:_spf.porkbun.com`. The
  Forward Email skill, and Fastmail's with `--mx`, edit the forwarding MX into theirs in
  place. NS records are never placeholders.
- **`create` is `ok` when a record with the same value exists, whatever its TTL.** An `ALIAS`
  below the apex is held alone at its name, as a CNAME is (RFC 1034). Host values (`CNAME`,
  `ALIAS`, `MX`, `NS`, `SRV`) compare lowercase without the trailing dot.
- **`fe_porkbun.py` keeps another mail host's apex MX** as a `CONFLICT` that holds the apex;
  `--force` replaces it.
- **Porkbun sandbox keys.** A `pk1_sb_` key runs on Porkbun's test system: the run prints
  `SANDBOX:` and refuses any answer not marked `sandbox: true`. `test_porkbun_sandbox.py` runs
  `porkbun.py` there when `~/.config/porkbun/credentials.d/sandbox` holds one.
- **`test_porkbun.py` and `test_configure_domain_fastmail.py`** run the scripts against the
  Porkbun fake in `test_configure_domain_email.py`.

### Changed
- **The domain skills move under `enine-porkbun`:**
  `enine-configure-domain-email-via-forwardemail` is `enine-porkbun-forwardemail`, and
  `enine-configure-domain-eninesites` is `enine-porkbun-eninesites`. `./install` leaves the
  old directories in `~/.claude/skills/`.

## 0.10.0 - 2026-10-28

### Changed
- **`settings.json` denies `ExitPlanMode`.** Plan mode shows each plan as text and stops;
  shift+tab leaves plan mode.

## 0.9.1 - 2026-10-23

### Fixed
- **`create_user.py --service` picks the next uid after the host's own services.** A run of
  held ids that reaches 999, the system accounts that `useradd -r` and `systemd-sysusers`
  allocate downward from 999, is left out of the highest service uid.

## 0.9.0 - 2026-10-21

### Added
- **`skills/linux-create-user/` (`/linux-create-user`) creates one user on a remote host over
  SSH**, as the host's own history made them: a person (uid 1000 and above) with optional sudo
  and GitHub keys, or a service account (uid below 1000) with an optional GitHub deploy key.
  Without a uid it picks the next free one, and it prints every default it used. It dry-runs
  by default; `--apply` writes and verifies. An existing account is never renumbered. A host
  name ssh does not know is matched by its host key to a name `known_hosts` does know.
- **`test_linux_create_user.py`** runs the script against a fake host and checks every script
  it sends with `bash -n`.

## 0.8.0 - 2026-10-18

### Added
- **The `commit-msg` hook refuses merge commits, Claude trailers, and a bump line that is not last.** It runs for every commit Claude Code makes, in any repo.
- **`settings.json` asks before a command moves a branch, and denies `gh pr merge` and `git commit -n`.** `attribution` stops the co-author and session trailers and the PR line, and `pull.ff=only` keeps pulls fast-forward.

## 0.7.0 - 2026-10-18

### Added
- **`CLAUDE.md` has a `## Threads` section.** One thread is current; each other thread has
  its own file, `.rclocal/threads/<tag>.md`, so every file has one writer. `[new: tag]`,
  `[tag]`, `now [tag]` and `done [tag]` open, file to, switch to and close a thread; parking
  phrases ("table", "later", "for now") open one too. A question or idea that changes no
  files gets a background agent that writes its answer into the thread's file and returns
  one line. A question about something the agent showed gets a short answer and does not
  change the current step; only an instruction does.
- **`CLAUDE.md` has `## Replies` and `## Approval` sections.** Replies lead with the verdict,
  show at most 5 items, keep my words, and explain any term that is not plain English.
  Approval separates roger (acknowledgement: "copy", "ok") from wilco (execute: "go",
  "engage"); a question asks to understand, and each reply opens with "Roger" or "Wilco".
  Nothing merges into main without a wilco for it. "Sitrep?" reports the task in progress,
  or else the tasks that remain in each thread.

## 0.6.0 - 2026-10-16

### Added
- **`skills/enine-configure-domain-eninesites/`** sets `ALIAS` records for a domain and its
  `www` to `eninesites.com`, or to the host `--to` names, replacing the web record each
  name holds. It always dry-runs first and asks the owner before `--apply` writes. It
  reuses the email skill's Porkbun client.
- **`test_configure_domain_eninesites.py`** runs the script against the Porkbun fake in
  `test_configure_domain_email.py`.

## 0.5.0 - 2026-10-16

### Added
- **`skills/enine-configure-domain-email-via-forwardemail/`, a skill and stdlib script that
  add a domain to Forward Email and set its Porkbun DNS.** The records come from the
  `zone_file` Forward Email's API returns for the domain, not from a list kept here. Other
  apex MX records are replaced, Forward Email's include is merged into an existing SPF
  record rather than adding a second one, DKIM and DMARC values are replaced, other apex TXT
  records are kept, and a CNAME that would share a name with another type is reported, not
  applied. Porkbun's parking placeholders are deleted; NS records never are. A plain run is
  a dry run, and the skill asks the owner before it runs `--apply`, which writes, re-reads
  the zone, runs Porkbun's preflight and asks Forward Email to verify. Keys are read from
  `~/.config/forwardemail/credentials` and `~/.config/porkbun/credentials`, and a file
  readable by others is refused.
- **`test_configure_domain_email.py`** runs the script against in-memory Forward Email and
  Porkbun fakes.

## 0.4.0 - 2026-10-15

### Added
- **`skills/omarchy-display-sizing/`, a skill and stdlib script that size an Omarchy
  display.** It derives the monitor scale from the panel's physical width (130 points per
  inch, which is 1.25 on a 27" iMac at 3840x2160). It then holds bar icons and height, the
  GTK interface font, the GTK text factor and Ghostty's font to targets, each through its own
  control, and verifies them live. The defaults are the owner's sizes in screen pixels:
  25px bar icons, 16px Chrome tab text and 23.3px Ghostty text. It does not use
  `omarchy display text size`, which moves the shell font, GTK and terminal together and
  cannot reach those sizes. `--check` audits without changing anything, and a second apply
  changes nothing. It finds the Hyprland session itself, so it runs over SSH.
- **`test_display_sizing.py`** pins the defaults to those screen-pixel sizes, pins the scale
  rounding the script restates from Omarchy, and runs the apply against a fake desktop.

## 0.3.0 - 2026-09-26

### Added
- **`hooks/compound-command-allow.py`, moved here from racecar and rewritten as one stdlib
  Python file.** It answers Claude Code's prompt for a compound command (`a && b`, `a | b`)
  when every part matches an `allow` rule, since Claude Code asks for those even when each
  part is allowed alone. It is user configuration rather than a racecar standard. Five fixes
  over racecar's copy:
  - it reads `deny` and `ask`; it looked for a `disallow` key, which does not exist;
  - it says nothing when a part runs a command it cannot see (`$(...)`, a backtick,
    `<(...)`) or redirects to or from a file, where it used to approve `ls $(anything)`;
  - it no longer crashes on an unclosed quote;
  - it no longer cuts a command short at every `#`;
  - a rule such as `ls *` now covers a bare `ls`, as it does in Claude Code.
- **`test_compound_allow.py` tests the rules in `dot-claude/settings.json`**, so a rule is
  tested as soon as it is added. For each `ask` and `deny` rule, the test also allows the same
  command, so it fails if the hook ever stops reading `ask` and `deny`.

### Changed
- **`CLAUDE.md` no longer tells an agent to stop at a runbook and one line.** "Commits and
  pushes are mine" stays, and so does "approving a prompt is a per-action act".

## 0.2.0 - 2026-09-26

### Added
- **`./install` installs `~/.claude` from a checkout**, so what lands is what you are looking
  at, unpushed changes included. It replaces each file under `dot-claude/` whole, first saving
  the previous `settings.json` and `CLAUDE.md` in `~/.claude/backups/`, and warns when
  `orgs.json` is missing. `--dry-run` lists what it would replace. The download still works
  for a machine with no clone.
- **`CLAUDE.md` carries a placeholder for repo installs.** racecar's `./install` replaces it
  with the `@RACECAR.md` import; without racecar it stays an inert comment, so the base config
  never depends on racecar being present.
- **The README says to re-run each repo's `./install` after installing this one.** Replacing
  `settings.json` removes the hooks those installs wrote, and nothing reports it, because the
  hooks that would notice are the ones removed.

## 0.1.1 - 2026-09-26

### Fixed
- **Deleting a remote branch is refused by the `pre-push` hook, not by `settings.json`
  rules.** The two rules for it (`git push * :*` and the `git -C` form) never matched: Claude
  Code reads a trailing `:*` as its old prefix syntax, so they matched only a literal `*`. The
  spelling that does match prints a warning on every start. git marks every deletion with an
  all-zero sha, so the hook refuses `:branch`, `--delete` and `-d` alike, including through an
  alias or a script. The `--delete` rules stay, as a refusal before git runs.

## 0.1.0 - 2026-09-24

### Added
- **The base Claude Code configuration** under `dot-claude/`: permissions, the auto-mode
  policy, UI preferences and generic commands, installed into `~/.claude` by a one-command
  download.
- **A `pre-push` hook that refuses any push outside the GitHub owners** listed in the private
  `~/.claude/orgs.json`, and every push when that file is missing or malformed.
