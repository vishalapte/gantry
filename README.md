# gantry

An agent configuration for Claude Code, Codex and Pi: the instructions and guardrails every
session runs under, and a set of skills that do real work, such as managing DNS at Porkbun,
setting a domain up for AWS SES, and searching, filing and sending mail.

What every harness reads lives under `shared/`; what one harness reads lives under `claude/`,
`codex/` or `pi/`. The tests and this README stay in the repo.

| Area | What it does | Where |
|---|---|---|
| [Settings and guardrails](#settings-and-guardrails) | Permissions, git hooks that refuse unsafe pushes and commits, auto-approval of safe compound commands | `shared/permissions.json`, `shared/git-hooks/`, `shared/hooks/`, `claude/settings.json` |
| [Porkbun](#porkbun) | Create, update, delete and read DNS records; capture, undo and preflight a zone | `shared/skills/qux-porkbun*/` |
| [Forward Email](#forward-email) | Create, update, delete and read Forward Email domains and aliases | `shared/skills/qux-forwardemail/` |
| [Domain setups](#domain-setups) | One run sets a domain's DNS for a mail service (Fastmail, Forward Email) or a website host | `qux-mail-configure/`, `qux-porkbun-eninesites/` |
| [AWS SES](#aws-ses) | Configure an SES identity and print the records it needs | `shared/skills/qux-aws-ses/` |
| [Mail](#mail) | Search, resolve and pin stored mail; draft and send through SES; rank DMARC reports; set a domain's mail DNS | `shared/skills/qux-mail/`, `shared/skills/qux-mail-dmarc/`, `shared/skills/qux-mail-draft/`, `shared/skills/qux-mail-configure/` |
| [Hosts and desktops](#hosts-and-desktops) | Create Linux accounts over SSH; size an Omarchy desktop's display | `linux-create-user/`, `omarchy-display-sizing/` |
| [Commands](#commands) | `/lint` and `/review` | `claude/commands/` |

## How the tools behave

Every script that changes something follows the same rules, so one habit covers them all:

- **A dry run by default.** Without `--apply` a script reads, prints exactly what it would
  change, and writes nothing. Each skill shows those rows and asks before it applies them.
- **Rows you can read.** `ok` already as asked, `CREATE`, `EDIT` (with the old value),
  `DELETE`, `CONFLICT` (cannot be applied, with the reason), `FAILED` (refused by the service).
- **Exit codes.** `0` done or nothing to do; `1` changes pending, a conflict, or something
  wrong found; `2` refused, such as a bad argument or a missing credential.
- **Credentials stay out of the repo.** Each section's **Credentials** names the file a tool
  reads. A key file holds `KEY=VALUE` lines and must be mode 600; a tool refuses one that
  others can read, and no tool prints a key.

## Install

    ./install --agent alice    # --dry-run lists what would be replaced

One run installs into Claude Code, Codex and Pi, from what is in the checkout, unpushed
changes included. Without `--agent`, it asks at a terminal and refuses anywhere else. A name is
lowercase letters, digits, `-` and `_`; it goes in place of `<agent>` in `shared/env.json`.

Every script runs on Python 3.14 (`python3.14` on PATH), standard library only. The one
exception is `omarchy-display-sizing`, which keeps `python3` because it runs on the desktop it
sizes.

| From | To | Read by |
|---|---|---|
| `shared/` (but `skills/`), `pi/` | `~/.gantry/` | every harness |
| `shared/skills/<name>` | `~/.agents/skills/<name>` | Codex, Pi; Claude Code through a link |
| `claude/` | `~/.claude/` | Claude Code |
| `codex/hooks.json`, a block in `config.toml`, an `AGENTS.md` link | `~/.codex/` | Codex |
| an `AGENTS.md` link, `extensions/gantry-guard.ts` link | `~/.pi/agent/` | Pi |

- **Claude Code.** `settings.json` is `claude/settings.json` plus every glob in
  `shared/permissions.json` as a `Bash(...)` rule plus `shared/env.json` as `env`.
  `CLAUDE.md` imports `~/.gantry/AGENTS.md`. `skills/<name>` and `git-hooks` are links into
  `~/.agents/skills` and `~/.gantry`, so every path that names `~/.claude/skills/...` still works.
- **Codex.** `AGENTS.md` links to `~/.gantry/AGENTS.md`. gantry's one handler is merged into
  the `Bash` PreToolUse group of `hooks.json`, beside any other repo's. `config.toml` gets one
  block at the top, between `# >>> gantry` and `# <<< gantry`, holding `approval_policy`,
  `sandbox_mode` and `shell_environment_policy.set`; install refuses if those keys are set
  outside it. Codex runs a new or changed hook only after you trust it in `/hooks`.
- **Pi.** `AGENTS.md` and `extensions/gantry-guard.ts` link into `~/.gantry`.

### Without a clone

    tmp=$(mktemp -d)
    curl -fsSL https://github.com/vishalapte/gantry/archive/refs/heads/main.tar.gz | tar -xz -C "$tmp"
    "$tmp"/gantry-main/install --agent alice

### What an install replaces

Every file gantry ships is replaced whole. `settings.json` and `CLAUDE.md` are replaced only when
gantry's part changed since the last install (its record is in `~/.gantry/claude/`), which
removes what other repos' installs, such as racecar's or delphi's, wrote there; otherwise they
are left alone. So after its own
work, `./install` runs each install listed in `~/.gantry/installs`, in order, from that install's
own directory, and stops at the first that fails; `--dry-run` is passed through. The file is
yours: one path per line, `#` for a comment, `~` allowed. gantry never ships or overwrites it.

    ~/dev/enineinc/racecar/install
    ~/dev/vishalapte/delphi/install
 `hooks.json` and `config.toml` are the
exceptions: only gantry's handler and block change.

`./install` copies every path it manages into a local git repository, `~/.gantry/current`, which
holds nothing else and is never pushed, and commits it: `~/.gantry/current/X` is a copy of
`~/.X`, so the folders are `claude/`, `codex/`, `pi/`, `agents/` and `gantry/`.
Before it writes, edits made since the last install are committed with the time alone,
`YYYY-MM-DD HH:MM:SS`; if that commit cannot be made, nothing is written. After it writes and
runs the installs listed in `~/.gantry/installs`, whatever they exit, the result is committed as
`<sha> | YYYY-MM-DD HH:MM:SS` when the checkout being installed has nothing uncommitted, else
the time alone; if that commit cannot be made, `./install` exits 1. Nothing is lost when a file
is replaced: `git -C ~/.gantry/current log` lists the installs, `git -C ~/.gantry/current show`
shows what the last one changed, and `git -C ~/.gantry/current show <commit>:<path>` brings back
a version. When nothing changed since the last commit, there is no new one.
Credentials, history, projects and memory are never touched, and file modes are kept, so
`statusline-command.sh` stays executable.

## Settings and guardrails

`shared/permissions.json` holds the shell-command rules: what runs (`allow`), what asks
(`ask`), what is denied (`deny`), as the globs Claude Code writes inside `Bash(...)`.
`claude/settings.json` holds Claude Code's rules for its other tools, the auto-mode policy, the
status line and UI preferences. Each harness keeps the rules its own way:

- **Claude Code** reads them as its own permission rules.
- **Codex** runs in the `workspace-write` sandbox with `on-request` approvals: `.git` is
  read-only and the network is off, so every git change (a commit included) and every network
  call asks. Its PreToolUse hook, `shared/hooks/guard.py --codex`, blocks what `deny` names,
  every push among them.
- **Pi** has no approvals of its own. `pi/gantry-guard.ts` sends each bash call to
  `guard.py --pi`: `deny` blocks, `allow` runs, anything else asks. With no screen to ask on
  (`pi -p`) it blocks what it would ask, and it blocks when the guard cannot run. When it
  cannot load `~/.gantry/env.json` (missing, unreadable, bad JSON, or no `core.hooksPath` in
  its `GIT_CONFIG_*`), it blocks every bash call and names the file and the error.

`shared/hooks/permissions.py` is the one matcher behind `guard.py` and Claude Code's
compound-command hook; `test_guard.py` holds what each rule must answer. It reads
`git -C <dir> <subcommand>` as `git <subcommand>`, and it treats a command it cannot read as
written (a `$` or brace expansion, `$(...)`, a subshell, a file redirect) as unreadable: denied
when a deny glob appears in its text, asked otherwise.

A rule applies to the command a wrapper runs, not only to the wrapper: the matcher reads past
`timeout`, `nice`, `nohup`, `stdbuf`, `time`, `command`, `builtin`, `exec`, `env`, `sudo`,
`doas`, `xargs`, `NAME=value` assignments, reserved words (`!`, `{`, `if`, `then`, `do`), a
path (`/usr/bin/git`), git's options before the subcommand (`--no-pager`, `--git-dir`), and
into the text `sh -c` and `eval` run, through any number of them. A wrapped command runs
without asking only when an allow rule names the wrapper and another names what it runs;
`xargs` never does, since it adds words from its input. A wrapper whose options it cannot
read, or one that runs its command another way (`ssh`, `caffeinate`, `watch` and the like),
is read as unreadable.

A glob's `*` matches any text, spaces included, so an `allow` glob covers every argument a
command takes. The tools in `allow` run without asking only in their read-only form: `find`
with `-delete`, `-exec`, `-ok`, `-fprint` or `-fls`, `pylint --init-hook`, and `--output` on
`git diff` or `git log` ask, as does any git config override (`git -c`, `--config-env`).

### Git hooks

The hooks apply only to commands an agent runs, never to your own terminal: `shared/env.json`
points git at `~/.gantry/git-hooks` (`GIT_CONFIG_*` setting `core.hooksPath`), and every
harness gets that env: Claude Code through `settings.json`, Codex through
`shell_environment_policy.set`, Pi through gantry-guard.
Every hook name other than `pre-push` and `commit-msg` is a symlink to `_dispatch`, which runs
the repo's own hook, so pre-commit and the rest keep working.

### Commits and pushes

- `git commit` and `git -C <dir> commit` run without asking. `--amend`, and each shorter
  spelling of it git accepts (`--am`, `--ame`, `--amen`), asks. `-n` and `--no-verify` (with
  its shorter spellings) skip the hooks, so they are denied. A short-option cluster holding
  `n`, such as `-qn` or `-an`, is denied too, unless the `n` is an option's value, as the
  message is in `-qmn` and `-m -qn` (`permissions.skips_hooks`; no glob can tell `-qn` from
  `--no-edit`).
- An agent never pushes. `shared/permissions.json` denies `git push` in every spelling it can
  read (`git -C <dir> push`, `git -c <key>=<value> push`, `env git push`, `bash -c "git push"`),
  `git send-pack`, which pushes without the pre-push hook, and `gh repo sync`. The pre-push hook refuses every push the rules miss, such as a git alias
  or a script. A side effect: a command whose text holds ` git push`, such as a grep for it or
  a commit message naming it, is denied too.
- Until the block is lifted, the hook's older checks are not reached: a push went only to a
  GitHub owner listed in the private `~/.claude/orgs.json` (template: `orgs.example.json`),
  and a push that deleted a remote ref was refused. Lifting the block is deleting the two
  lines at the top of `shared/git-hooks/pre-push`.
- Skipping or redirecting hooks (`--no-verify`, `core.hooksPath`, `GIT_CONFIG_*`) is denied.
- `gh` has no hook point: public gists, public repo creation and visibility changes are
  denied in `shared/permissions.json`; other `gh` writes ask.
- `gh api` can write a branch without `git push`, so every `gh api` call that can write is
  denied: one with a method (`-X`, `--method`), a field (`-f`, `-F`, `--field`,
  `--raw-field`) or a body (`--input`), and every `gh api graphql`, which always POSTs. A
  read still asks: `gh api repos/<owner>/<repo>/branches/<branch>`, with query parameters in
  the path (`'pulls?state=all'`), not in `-f`.

### Commits

- In any repo, a commit an agent makes is refused when it carries a `Co-Authored-By: Claude`
  or `Claude-Session:` trailer.
- A merge commit is refused on a detached HEAD and on a branch whose
  `origin` is on GitHub and whose GitHub rules include `required_linear_history` (read with
  `gh api repos/<owner>/<repo>/rules/branches/<branch>`). When that lookup fails, the merge
  is refused too. Any other branch may take a merge commit.
- `git commit -n` is denied like `--no-verify`.
- `pull.ff=only` makes a pull that cannot fast-forward fail instead of merging.
- Commands that move a branch (merge, reset, rebase, cherry-pick, revert, `branch -f` and the
  like) ask first; `gh pr merge` is denied.

### Compound commands

Claude Code asks before `a && b` or `a | b` even when each part is allowed.
`claude/hooks/compound-command-allow.py` approves such a command when every part matches an
`allow` rule and none matches an `ask` or `deny` rule; otherwise it stays silent and Claude
Code decides as usual. It never approves a part it cannot see, such as `$(...)` or a `$`
expansion. It denies a command with a part such as `git commit -qn`, which the allow rule
`git commit *` would otherwise run. When
`~/.gantry/hooks/permissions.py` is missing it stays silent too.

### Plan mode

`ExitPlanMode` is denied, so plan mode shows each plan as text and stops; leave it with
shift+tab.

## Porkbun

`/qux-porkbun` drives one script, `skills/qux-porkbun/porkbun.py`. With no arguments it
prints its help. `/qux-porkbun-create`, `-update`, `-delete`, `-list` and `-domain` are the
same skill with the verb fixed; all follow `skills/qux-porkbun/PROCEDURE.md`.

### Verbs

| Verb | Does |
|---|---|
| `create <TYPE> <name> <target>` | adds the record; `ok` when the same value is there |
| `update <TYPE> <name> <target> [--match P]` | edits the one record of that type at the name, or the one whose value starts with `P` |
| `delete <TYPE> <name> [target \| --all]` | removes the record holding `target`; with none, the one record of the type; several need `--all` |
| `list` | the account's domains, one row per name with its TLDs |
| `domain <name> [--type T]` | the records at a name and under it |
| `capture <domain>` | copies the records a domain's live nameservers publish into Porkbun's zone, before the nameservers move |
| `history <domain>` / `restore <domain> <point>` | the zone's restore points, and putting one back (`--prune` also deletes what was added since) |
| `check <domain> --intent I` | Porkbun's preflight for `move-nameservers`, `transfer-out` or `enable-dnssec` |

### What every write guarantees

- **One SPF and one DMARC record per name** (RFC 7208, RFC 7489). `create` of an SPF record
  attaches it to the one there: missing terms are added, the record's `all` stays as set, and
  a record without one gets `-all`. `create` of a DMARC record where another exists is a
  `CONFLICT` that `update --match v=DMARC1` replaces.
- **A CNAME stands alone at its name** (RFC 1034), and an `ALIAS` below the apex counts as one.
- **Porkbun's placeholders are left alone by `create`, `update` and `delete`**: records
  pointing at its parking page (`pixie.porkbun.com`, `uixie.porkbun.com`), MX to its email
  forwarders (`fwd1`, `fwd2.porkbun.com`) and an SPF record naming only
  `include:_spf.porkbun.com`. The one exception: `create` of an SPF record replaces that SPF
  record, and drops `include:_spf.porkbun.com` from any SPF record it merges into. `capture`
  and `/qux-porkbun-eninesites` delete them. `/qux-mail-configure` deletes them only at the names
  it writes, and edits the forwarding MX in place, with `--receive`. NS records are never
  placeholders.
- **A refused write stops only its own name**, printed as `FAILED` with Porkbun's code, hint,
  the records in the way and the request id. Writes run name by name, deletes first.
- **Safe retries.** Every write carries an `Idempotency-Key`, and a write or read that meets a
  rate limit, a server error or no answer is resent up to three times.
- **Porkbun checks the dry run too.** Each planned create is sent with `dryRun: true` and
  Porkbun's verdict is shown on the row.

### Credentials

| Account | File | Keys |
|---|---|---|
| the default | `~/.config/porkbun/credentials` | `PORKBUN_API_KEY`, `PORKBUN_SECRET_API_KEY` |
| any other, chosen with `--account NAME` | `~/.config/porkbun/credentials.d/NAME` | the same two |

    mkdir -p ~/.config/porkbun
    printf 'PORKBUN_API_KEY=pk1_...\nPORKBUN_SECRET_API_KEY=sk1_...\n' > ~/.config/porkbun/credentials
    chmod 600 ~/.config/porkbun/credentials

Every skill that writes Porkbun records reads these files: the ones above, the domain setups
and `qux-aws-ses`'s printed commands. Porkbun also needs API access turned on for each
domain (porkbun.com > Domain Management); a run without it says so and names the domain.

### Sandbox

A key starting `pk1_sb_` runs on Porkbun's test system instead of the live zones. The output
starts `SANDBOX:`, and any answer not marked sandbox is refused, so a sandbox key can never
change a real zone.

## Forward Email

`/qux-forwardemail` (`forwardemail.py`) changes a domain's settings and its aliases at
[Forward Email](https://forwardemail.net). It sets no DNS; `/qux-mail-configure`
(below) does that.

### Verbs

| Verb | Does |
|---|---|
| `create domain <domain>` / `create alias <name@domain> <recipient>...` | Adds it; `ok` when it exists with the values given, `CONFLICT` when it exists with others, which `update` changes |
| `update domain <domain>` / `update alias <name@domain>` | Changes only the values given; an alias's recipients replace its list |
| `delete domain <domain>` / `delete alias <name@domain>` | Removes it; the row says how many aliases a domain holds, or that an alias has a mailbox |
| `list` | Every domain on the account, with its plan and whether its MX and TXT records check out |
| `domain <domain>` | The domain's settings and every alias with its recipients |

Values go in as `--set K=V`, one field of Forward Email's API each: `--set ignore_mx_check=true`
keeps a domain's current mail host, `--set is_enabled=false` turns an alias off. A bare
`forwardemail.py` lists every field. `*@example.com` is the catch-all alias. A field a read
does not return, such as an alias's description, is sent and named in the row as not read back.

### Credentials

`~/.config/forwardemail/credentials`, mode 600, holding `FORWARDEMAIL_API_KEY=...`, the API
token from your Forward Email account. The client, `forwardemail_client.py`, is the one the
mail setup below uses too, so installing `qux-mail` needs this folder and `qux-porkbun`
beside it.

## Domain setups

Each of these works out a domain's records from the service that uses them and writes them
through the same plan (`shared/skills/qux-dns/dns_records.py`) and the same Porkbun client, with
the same dry run and guarantees. `qux-dns` is a library, not a command: the DNS record logic and
the HTTP and credentials every API client shares, naming no provider. Both read the
[Porkbun credentials](#credentials); the mail setup picks an account with `--dns-account NAME`,
the eninesites one with `--account NAME`.

### Mail services

`/qux-mail-configure` (`mail.py configure <domain> --service S`) sets the domain's DNS for
`fastmail` or `forwardemail`. `--send`
sets the records the service sends with, `--receive` its MX; both may be given, and with
neither the run only reports. Before any service's code it checks, in order: the domain is a
domain name (`.` and `..` are refused), the service and `--dns-provider` (`porkbun`, the
default) are known, every credential is readable, the provider holds the domain as a zone, and
the zone reads. Another mail host's MX, a DMARC record other than gantry's canon
(`v=DMARC1; p=reject; pct=100; rua=mailto:dmarc@<domain>`, compared tag by tag) and a DMARC
delete change only with `--force`; the canon over any DMARC, an SPF include and Porkbun's own
placeholders need none. Forward Email's zone file gets the canon in place of its own DMARC,
whose reports would go to Forward Email instead of dmarc@.

A record mail does not use is left alone, a Porkbun placeholder included when the run writes
nothing at its name. A record that differs from what the service publishes is fixed: an MX host
already there keeps its record and only its priority is edited. A missing record is created.
The dry run lists every row, and a write held behind a `CONFLICT` at its name shows as `HELD`.
`--apply` prints each write as it lands.

| Service | `--send` writes | `--receive` writes | Source |
|---|---|---|---|
| `fastmail` | three DKIM CNAMEs, the SPF include | its two MX | Fastmail's "Manual DNS configuration" |
| `forwardemail` | from Forward Email's zone file, what mail needs: SPF, DKIM, return path, verification TXT, the canon DMARC; not its SRV or autoconfig/autodiscover CNAMEs. Refused on the free plan, which does not send | the MX and verification TXT, then Forward Email's verify-records | the zone file, held to `forwardemail.toml`; for a domain not there yet, `--apply` only adds it and the next dry run shows its records |

A Fastmail run ends with the steps its API cannot do, such as adding the domain at Fastmail.

`--service` and `--dns-provider` pick apart, so every pair runs: a service module
(`mail_fastmail.py`, `mail_forwardemail.py`) says which records it wants and names no provider;
a provider module (`porkbun_client.py`) reads and writes a zone and knows no mail; gantry's mail
policy, the canon DMARC and the `--force` rule, is `qux-mail/mail_dns.py`. A new service or
provider is one module, one row and one records file.

The records themselves are data, one file per provider, DNS or service, in
`shared/skills/qux-dns/records/`: `porkbun.toml` (its placeholders), `fastmail.toml`,
`forwardemail.toml`, and `gantry.toml` for the canon DMARC. Forward Email's reply supplies the
values it issues for a domain; a record it asks for that its file does not declare is refused,
so when Forward Email changes a record, edit the file.

**Credentials:** Porkbun's, and for `forwardemail` the
[Forward Email credentials](#credentials-1).

### eninesites

`/qux-porkbun-eninesites` (`configure_eninesites.py <domain>`) points the domain and `www`
at `sites.eninesites.com` with `ALIAS` records, or at the host `--to` names.

**Credentials:** Porkbun only.

## AWS SES

`/qux-aws-ses` (`skills/qux-aws-ses/ses_identity.py <domain>`) sets a domain up to send
through SES, or confirms that it already is.

### What it sets

1. **At SES**: it creates the domain's identity, or sets it to 2048-bit Easy DKIM and MAIL
   FROM `hermes.<domain>`. Without `--profile` it says the SES half was skipped.
2. **At Porkbun**: it reads the zone first, then gives each record SES needs one row: the three
   DKIM CNAMEs (one row), the MAIL FROM MX, the MAIL FROM SPF, and DMARC with `p=reject`.

   | in the zone | provided | row |
   |---|---|---|
   | no | yes | `CREATE`: its `porkbun.py create` command prints |
   | no | no | `ERROR` |
   | yes | matches | `CONFIRM` |
   | yes | differs | `PROMPT`: the update prints, delete the zone's and create the provided |

   With no DKIM tokens given, the DKIM row confirms the three the zone holds in AWS form. When
   every row is `CONFIRM` it prints `CONFIRMED: <domain>`. The script writes nothing at Porkbun;
   the skill runs the printed commands on approval, and a `PROMPT` row defaults to doing nothing.

### Region and MAIL FROM

They come from the domain's entry in the [sender config](#sender-config), else `us-east-1`
and `hermes`; `--region` and `--mail-from` override them. A domain the sender config does not
list gets an entry there, shown in a dry run and appended on `--apply`: `mail_from`, `region` when
it is not the default, `# sends_for = []`, and the profile line commented out, holding the profile
most listed domains use. With no
sender config set, or no file at its path, nothing is added (the file is never created), and a domain already listed is flagged; its entry is never
changed. After it creates records, the skill adds the domain this way without asking.

### Credentials

| For | Where |
|---|---|
| SES | an AWS CLI profile in `~/.aws/config` and `~/.aws/credentials`, passed as `--profile NAME`; it must be allowed to read and change SES identities in the domain's account |
| the records | the [Porkbun credentials](#credentials), read by the script to see the zone and by the printed commands to write it |

The two halves never share a credential. Without `--profile` the SES half is skipped; the zone
is always read, so the Porkbun credentials are required.

## Mail

`/qux-mail` drives `skills/qux-mail/mail.py`, which works a mail store on disk and sends
through SES. It is standard-library Python only.

### Verbs

| Verb | Does | Writes |
|---|---|---|
| `search` | finds stored mail by `--from --to --cc --bcc --subject --after --before`, or a Gmail-style `--query`, newest first | nothing |
| `resolve <message-id>` | prints the path of the stored `.eml` for a Message-ID | nothing |
| `pin <message-id>...` | locks each stored `.eml` with the macOS immutable flag; `--check` reports unlocked ones, `--unpin` unlocks | with `--apply` |
| `draft` | builds a draft, the exact bytes SES will send, and shows it with its ID; `draft ID` with a message adds an edit; with no arguments, lists drafts and sent mail; `/qux-mail-draft` writes one, subject and body included | a draft only |
| `send ID/EDIT` | shows that edit as it will go; with `--apply`, sends it through `aws sesv2 send-email` | with `--apply` |
| `delete ID` | removes a draft and every edit | with `--apply` |
| `settle ID` | clears a draft whose send was cut off: `--not-sent` makes it a draft again, `--message-id` records it as sent | with `--apply` |
| `dmarc` | reads every DMARC report in the store and ranks threats, holes and statistics; `/qux-mail-dmarc` runs it | nothing |
| `configure <domain> --service S` | sets the domain's DNS for a mail service, as [Domain setups](#mail-services) says; `/qux-mail-configure` runs it | DNS, with `--apply` |

### Search

A term matches whole words, as in Gmail: `oci` finds "OCI card" but not "Social", and `art*`
is a prefix. An address or domain still matches whole, since `@` and `.` separate words. The
flags and `--query` share one grammar: words side by side are ANDed, `or` and `and` in any
case combine them, `-word` excludes, quotes make a phrase, and `--from X` is `from:(X)`.

### Sending

A draft is a folder named by its ID, a UUID made from its creation time, so an ID is never used
twice. The folder keeps every edit: `<ID>/1.eml`, `<ID>/2.eml`, each with its `.json`.
`send ID/EDIT --apply` takes only the newest edit, so what goes out is what was shown: an edit made
after an approval needs its own. The draft is marked `sending` before SES is called, so a retry
cannot send it twice; `settle` clears the mark when a send was cut off. A send removes the folder
and adds one line to the sent log. The From header, display name included, is delivered as
drafted; SES sets the Date.

### DMARC

`dmarc` reads the messages whose To header names a dmarc@ or dmarc+<tag>@ address, on any domain, for what each
holds; a report sent to any other address, such as security@, is not read. Anyone can send to
that address, so a report is reviewed only when the receiving server's own
Authentication-Results says `dkim=pass` for a domain aligned with its From domain (the same
domain, or one under the other). That header is the topmost one, with the ones directly below it
from the same server, and only from a server in `TRUSTED_RECEIVERS` in
`skills/qux-mail/mail_dmarc.py` (Fastmail and Gmail); ARC results are not read. Any other report
is not opened, and the output lists it under UNAUTHENTICATED by its From address.
An aggregate report (RFC 7489) is XML, zipped, gzipped or bare, read from its bytes whatever its label says; a
failure report (RFC 6591) is a multipart/report with a `message/feedback-report` part. A
report kept in two mailboxes counts once. The output runs threats, failure reports, holes,
then statistics: blocked attempts, and counts by domain, reporter, month and sender.

- **Threat**: a source IP that failed DMARC for a domain and that the owner can act on.
  `high` when a receiver delivered it, `low` when every message was quarantined or rejected but
  a report says the IP passes (perhaps the domain's own sender, turned away). Anyone can sign a
  report, so a pass never lowers a delivered threat: "Pass claimed by" shows the From domain of
  the mail that claimed it, for the owner to judge. Recent means within `--days` (default 30).
- **Blocked**: a source no report says passes, whose every message was quarantined or rejected.
  That is the policy working, so it is counted per domain in the statistics, not as a threat.
- **Hole**: `p=none`, `pct` below 100, `sp=none`, a legitimate sender whose mail passed on SPF
  alone (a forward of it fails), or a domain with no report for 60 days. A policy is as
  published on the last report's date. A hole whose newest evidence is over 60 days old is not
  reported, nor is a sender whose newest passing mail passed DKIM: it may be fixed since.
- Exit 1 on a recent high threat, a recent failure report, or a high hole.

Each report is untrusted: an attachment's decompressed size is capped at 50 MB, all members of
a zip together, and a zip may hold at most 16 XML members. An attachment past either limit, or
one that will not open (an encrypted or deflate64 zip member included), is counted as
unparseable without hiding the others in the same message.

### Environment variables

The skill holds no path and no sender. Each of four paths comes from a flag or an environment
variable, the flag winning. None has a default: a verb that needs one that is not given
refuses and names both.

| Variable | Flag | Holds | Needed by |
|---|---|---|---|
| `ENINE_MAIL_STORE` | `--store DIR` | the mail store | `search`, `resolve`, `pin`, `dmarc`; a reply's threading |
| `ENINE_MAIL_SENDERS` | `--senders FILE` | the sender config | `draft` and `send` with message arguments; `qux-aws-ses` |
| `ENINE_MAIL_DRAFTS` | `--drafts DIR` | the drafts folder | `draft`, `send`, `delete`, `settle` |
| `ENINE_MAIL_SENT` | `--sent FILE` | the sent log, one JSON line per send | listing drafts, `send --apply`, `settle`; a reply's threading |
| `ENINE_MAIL_LOG` | `--log FILE` | the log: each error caught, crash and refusal, one line each | every verb; unset, the first line that would go there is a warning on stderr |

`shared/env.json` sets them, and `ENINE_MAIL_IDENTITY` ([below](#the-owner-address-file)), so every
agent session finds them, and `./install --agent NAME` puts the agent's name in place of `<agent>`:

    "env": {
      "ENINE_MAIL_STORE": "~/.data/mail",
      "ENINE_MAIL_IDENTITY": "~/.config/<agent>/identity.json",
      "ENINE_MAIL_SENDERS": "~/.config/<agent>/senders.toml",
      "ENINE_MAIL_DRAFTS": "~/.local/share/<agent>/drafts",
      "ENINE_MAIL_SENT": "~/.local/share/<agent>/sent.jsonl",
      "ENINE_MAIL_LOG": "~/.local/state/qux-mail/log/qux-mail.log"
    }

**One bad message never ends a run.** `search`, `resolve`, `pin` and `dmarc` read each message
inside its own `try`, catching any exception: Python's email parser raises a different one for
each kind of malformed header, so no list of types is safe. A message that raises is skipped,
named in the output with its error, and logged; `resolve` and `pin` say when a message-id they
could not find may be in one of them, and `dmarc` lists them under UNREADABLE. A value read
another way (a header kept as written, a date left empty) is logged too, and the message is
still read. A `pin` whose lock fails for one file still locks the rest, and exits 1.

**The log** is wicket's format (wicket's README, "Logs"): the syslog file header, then logfmt.

    2026-12-09T14:02:11+05:30 vulcan qux-mail[5120]: level=warning event=resolve.file outcome=unreadable file=/x/a.eml from=a@example.org to=b@example.net error=RecursionError at=mail_store.py:150

`event=<verb>.<step>`; `outcome=unreadable` for an item skipped, `fallback` for a value read
another way, `refused` (with `exit=` and the refusal) and `crashed` on `event=qux-mail.end`.
A line names a message by `file=` and the bare addresses in its From and To, read from the raw
bytes; `error=` is the exception's type and `at=` the file and line in qux-mail. No line holds
mail content: no subject, body, header or date value, and no exception's message, which can
quote one. The screen still shows the full error. The file is made `0600` in a `0700`
directory, appended to, and never rotated. Only `mail.py` writes it: delphi loads
`mail_eml.py` and logs nothing. wicket logs fetching and filing mail; this log covers reading
it afterwards, and the outgoing verbs.

### The store

    <store>/<account>/messages/<YYYY>/<MM>/<stem>.eml
    <store>/<account>/manifest/<YYYY>.jsonl        optional, one JSON line per message

One file per message, never moved, and no folders (wicket's ADR-MAIL, 2026-11-14). The stem
and the month are wicket's to choose, and only wicket writes there: `wicket ingest --src FILE`
files an `.eml`, and `/qux-mail` runs it when asked to file one. When an
account has a manifest, keyed by Message-ID, `resolve`, `pin` and subject searches answer
from it (its rows name each file by `stem`) instead of opening every file.

### The owner-address file

JSON listing your own addresses. No verb here reads it; `ENINE_MAIL_IDENTITY` names it for other
programs that need to tell your mail from other people's:

    {"owner_addresses": ["alice@example.com", "alice@example.org"]}

### Sender config

TOML, one entry per domain you send from. A setting missing from the entry comes from
`[defaults]`, and `{domain}` is replaced with the sending domain. `profile` has no default.

    [defaults]
    region = "us-east-1"
    name = "Alice Example"
    bcc = "alice@example.com"

    [domains."example.com"]
    profile = "ses-example"        # the AWS profile that sends
    mail_from = "hermes"           # read by qux-aws-ses
    reply_to = "alice@{domain}"

A domain not listed, or marked `deprecated = true`, is refused.

### Credentials

`send` calls `aws sesv2 send-email` with the domain's `profile` and `region` from the sender
config. That profile lives in `~/.aws/config` and `~/.aws/credentials` and must be allowed to
send email through SES in the domain's account. Nothing else in the skill needs a credential.

### As a library

`skills/qux-mail/mail_eml.py` reads `.eml` files for other programs: `decode_hdr`,
`msg_date`, `html_to_text`, `body_text`, `account_dirs` and `get_body(msg, type="text")`,
which returns a message's body as plain text, as HTML with `type="html"`, or every text part
as a JSON list with `type="json"` (`{"type", "content", "attachment", "filename", "depth"}`,
where `depth` counts the attached messages a part sits in).

## Hosts and desktops

### Linux users

`/linux-create-user` (`create_user.py [login@]host name`) creates one account on a remote host
over `ssh <host> sudo -n bash -s`. A uid of 1000 or more is a person (bash, `/home/<name>`,
optional sudo, SSH keys from `github.com/<id>.keys`); below 1000 a service account (nologin,
`/var/lib/<name>`, optional GitHub deploy key). It reads the host, prints the plan, writes only
with `--apply`, and reads the host again to verify. It never renumbers an account.

**Access:** your SSH config and keys reach the host, and the login account has passwordless
sudo there (`sudo -n`). A host key ssh cannot find under any name is refused, with its fingerprint
and the command that trusts it once.

### Omarchy display sizing

`/omarchy-display-sizing` (`display_sizing.py`) holds an Omarchy desktop's display sizes to
one set of targets for 27" iMacs: monitor scale, bar, GTK font and text factor, and Ghostty's
font. It derives the scale from the panel's physical width, so a 2560x1440 panel gets 1.0 and
a 3840x2160 one 1.25. `--check` audits and changes nothing. It runs over SSH as the desktop
user:

    ssh imac01 python3 .claude/skills/omarchy-display-sizing/display_sizing.py --check

**Access:** SSH as the desktop user; it changes only that user's settings.

## Commands

- **`/lint`** runs pylint and black in audit mode, reports the findings, and asks before
  fixing anything.
- **`/review`** reviews code for bugs, flaws and quality issues and runs benchmarks. It is
  read-only.

## Tests

    python3.14 -m unittest discover -p 'test_*.py'

| Tests | Cover |
|---|---|
| `test_git_boundary`, `test_compound_allow`, `test_guard` | the push and commit hooks; the compound-command hook and the Codex/Pi guard against every rule in `shared/permissions.json` |
| `test_install` | `./install` into a scratch home: Claude Code, Codex and Pi |
| `test_pi_guard` | `pi/gantry-guard.ts` under `node`: an unloadable `env.json` blocks every bash call; skipped without Node 22.18 or later |
| `test_porkbun`, `test_configure_domain_eninesites` | the Porkbun scripts, against a Porkbun fake |
| `test_mail_configure`, `test_mail_configure_fastmail` | `mail.py configure`, against Porkbun and Forward Email fakes |
| `test_porkbun_sandbox` | `porkbun.py` itself on Porkbun's sandbox, when `~/.config/porkbun/credentials.d/sandbox` holds a `pk1_sb_` key; skipped otherwise |
| `test_forwardemail` | `forwardemail.py`, against a fake Forward Email |
| `test_aws_ses` | `ses_identity.py`, against a fake SES |
| `test_mail`, `test_mail_search`, `test_mail_send` | the mail verbs, in a temporary store, with the `aws` call replaced |
| `test_mail_dmarc` | the `dmarc` verb: finding DMARC reports, reading them, ranking threats, holes and statistics |
| `test_linux_create_user`, `test_display_sizing` | the host and desktop scripts |

No test reads your mail, configuration or credentials, or sends anything. Every address in
them is a placeholder (`example.com`, `alice`, `192.0.2.x`).
