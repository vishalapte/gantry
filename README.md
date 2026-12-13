# gantry

gantry is one configuration for three AI coding agents: Claude Code, Codex and Pi. It gives
every agent session the same instructions, the same rules for which shell commands run, ask or
are refused, and git hooks that stop an agent from pushing. It also ships skills (task
procedures an agent can run) that do real work: DNS at Porkbun, Forward Email aliases, AWS SES
setup, and searching, drafting and sending mail.

It is one person's working setup, published as is. Install it if you want an agent that never
pushes, asks before it rewrites history, and dry-runs every change it makes to a service. Read
[Install](#install) first: it replaces the agent config files it ships, whole.

| Part | What it gives you | Where in the repo |
|---|---|---|
| [Instructions](#instructions) | How the agent should talk to you and take approval | `shared/AGENTS.md` |
| [Command rules](#command-rules) | What runs, what asks, what is refused, in all three agents | `shared/permissions.json`, `shared/hooks/` |
| [Git hooks](#git-hooks) | No agent push, no Claude trailers, no merge commits where history must stay linear | `shared/git-hooks/` |
| [Claude Code settings](#claude-code-settings) | Settings, status line, plan mode, compound commands | `claude/` |
| [Skills](#skills) | DNS, Forward Email, SES, mail, Linux users, desktop display sizing | `shared/skills/` |
| [Commands](#commands) | `/lint` and `/review` in Claude Code | `claude/commands/` |

## Install

    git clone https://github.com/vishalapte/gantry && cd gantry
    ./install --agent alice --dry-run    # lists every file it would replace; writes nothing
    ./install --agent alice

`--agent` names the agent (lowercase letters, digits, `-`, `_`). It goes into the mail paths in
`shared/env.json` (see [Mail](#mail)). Without `--agent`, install asks at a terminal and refuses
anywhere else. It installs what is in the checkout, uncommitted changes included.

Without a clone:

    tmp=$(mktemp -d)
    curl -fsSL https://github.com/vishalapte/gantry/archive/refs/heads/main.tar.gz | tar -xz -C "$tmp"
    "$tmp"/gantry-main/install --agent alice

**You need** `python3.14` on PATH (every script is standard-library Python 3.14, except
`omarchy-display-sizing`, which uses `python3` on the desktop it sizes) and `git`. Some parts
need more: the `aws` CLI for SES and sending mail, `gh` for the merge-commit check, `jq` for
the status line, `ssh` for the host skills, macOS for `pin`.

### What install changes

| From the repo | To | Read by |
|---|---|---|
| `shared/` except `skills/`, and `pi/` | `~/.gantry/` | every agent |
| `shared/skills/<name>` | `~/.agents/skills/<name>` | Codex and Pi; Claude Code through a link in `~/.claude/skills/` |
| `claude/` | `~/.claude/` | Claude Code |
| a hook in `hooks.json`, a block in `config.toml`, an `AGENTS.md` link | `~/.codex/` | Codex |
| an `AGENTS.md` link, an `extensions/gantry-guard.ts` link | `~/.pi/agent/` | Pi |

- **Claude Code.** `~/.claude/settings.json` is built from `claude/settings.json`, plus every
  rule in `shared/permissions.json` as a `Bash(...)` rule, plus `shared/env.json` as `env`.
  `~/.claude/CLAUDE.md` imports `~/.gantry/AGENTS.md`.
- **Codex.** gantry adds one handler to the `Bash` PreToolUse group in `hooks.json`, beside any
  others. `config.toml` gets one block at the top, between `# >>> gantry` and `# <<< gantry`,
  setting `approval_policy`, `sandbox_mode` and `shell_environment_policy.set`; install refuses
  if your file sets those keys outside the block. Codex runs a new or changed hook only after you
  trust it: open `codex` and run `/hooks` once.

**Every file gantry ships is replaced whole**, not merged. Two exceptions keep your edits:

- `~/.codex/hooks.json` and `~/.codex/config.toml`: only gantry's handler and block change.
- `~/.claude/settings.json` and `~/.claude/CLAUDE.md`: rewritten only when gantry's version of
  them changed since the last install (the record is in `~/.gantry/claude/`), else left alone.

Files gantry does not ship (credentials, session history, projects, memory) are never touched. File
modes are kept, so `statusline-command.sh` stays executable.

**Other tools that write into the same files** (for example a second repo whose own install
adds a line to `CLAUDE.md`) lose that line when gantry rewrites the file. List their installers
in `~/.gantry/installs` and gantry runs them after itself, in order, each from its own
directory, stopping at the first that fails; `--dry-run` is passed on. The file is yours: one
path per line, `#` for comments, `~` allowed. gantry never ships or overwrites it.

    ~/src/other-tool/install
    ~/src/another-tool/install

### The local history: nothing is lost

Install keeps a copy of every file it manages in a local git repository, `~/.gantry/current`.
`~/.gantry/current/X` is a copy of `~/.X`: `claude/settings.json` is `~/.claude/settings.json`,
and the folders are `claude/`, `codex/`, `pi/`, `agents/` and `gantry/`. It is never pushed and
holds nothing else.

| To | Run |
|---|---|
| list the installs | `git -C ~/.gantry/current log` |
| see what the last install changed | `git -C ~/.gantry/current show` |
| get back an old version of a file | `git -C ~/.gantry/current show <commit>:claude/settings.json` |

Each install makes up to two commits:

1. Before writing: any edits you made since the last install, with the time as message
   (`YYYY-MM-DD HH:MM:SS`). If this commit fails, install writes nothing.
2. After writing and running `~/.gantry/installs`: the result, as `<sha> | <time>` when the
   checkout had no uncommitted changes, else the time alone. If this commit fails, install exits 1.

A commit is skipped when nothing changed. `--dry-run` writes no history.

## What every agent session gets

### Instructions

`shared/AGENTS.md` is the instruction file all three agents load. It is written in the first
person, for its author: read it before you install, and edit it to make it yours. It sets
approval words ("ok" and "roger" acknowledge; "wilco" and "go" mean execute; nothing goes onto
`main` without a "wilco"), a reply style (verdict first, at most five items), side topics filed
as `.rclocal/threads/<tag>.md`, and the intent behind the command rules below.

### Command rules

`shared/permissions.json` holds the shell-command rules as globs, the same text Claude Code
writes inside `Bash(...)`. Deny wins over ask, ask over allow.

| Outcome | Commands |
|---|---|
| **Runs** without asking | read-only tools (`find`, `grep`, `wc`, `ls`, `git status`/`diff`/`log`, `pylint`, `black --check`, `pytest`, `manage.py`), and `git commit` |
| **Asks** first | `git commit --amend` in any spelling git accepts; anything that moves a branch (`merge`, `reset`, `rebase`, `pull --rebase`, `cherry-pick`, `revert`, `am`, `update-ref`, `branch -f`/`-M`, `checkout -B`, `switch -C`, a forced `fetch`); `find -delete`/`-exec`; `git -c` and `--config-env`; `manage.py` commands that write (`migrate`, `loaddata`, `shell` and the like); any `gh` write not denied below |
| **Refused** | every push (`git push` in any spelling, `git send-pack`, `gh repo sync`); `gh pr merge`; `gh api` with a method, field or body, and every `gh api graphql`; `gh gist create`, a public `gh repo create`, `gh repo edit --visibility`; skipping or redirecting hooks (`--no-verify`, `git commit -n` or a cluster like `-qn`, `core.hooksPath`, `GIT_CONFIG_*`); `manage.py flush` and `sendtestemail` |

A command no rule names gets the agent's own default: Claude Code asks (or its auto mode
decides), Pi asks, Codex's sandbox decides.

**One surprise:** any command whose text holds ` git push`, such as a grep for it or a commit
message that names it, is refused.

The matcher reads through wrappers (`timeout`, `env`, `sudo`, `sh -c` and the rest) and reads
`git -C <dir>` as `git`. A command it cannot read (`$(...)`, a redirect to a file) is refused if
a deny glob appears in its text, asks if an ask glob does, and otherwise gets the agent's
default. Details: `shared/hooks/permissions.py`; expected answers: `test_guard.py`.

Claude Code applies the rules as its own permission rules, and a hook adds the matcher's verdict
on top (see [Compound commands](#compound-commands)). Codex adds its sandbox, so every git
change and every network call asks, plus a hook that refuses what `deny` names. Pi asks through
the gantry-guard extension, and refuses when it cannot ask (`pi -p`). Details:
`shared/AGENTS.md` and `pi/gantry-guard.ts`.

### Git hooks

The hooks apply only to commands an agent runs, never to your own terminal: `shared/env.json`
points git at `~/.gantry/git-hooks` for agent sessions only. It also sets `pull.ff=only`.

- **`pre-push`** refuses every push, however it was started, catching what the rules miss.
- **`commit-msg`** refuses a `Co-Authored-By: Claude` or `Claude-Session:` trailer, and a merge
  commit on a detached HEAD or on a GitHub branch whose rules require linear history (checked
  with `gh`; a failed lookup refuses too).
- **Every other hook** runs the repo's own hook of that name, so `pre-commit` keeps working.

`pre-push` also holds a dormant check, a push only to owners in `~/.claude/orgs.json`; see the
comment in `shared/git-hooks/pre-push`.

### Claude Code settings

`claude/settings.json` adds Claude Code's rules for its other tools, the auto-mode policy, UI
preferences, and no Claude attribution on commits or pull requests. The status line
(`statusline-command.sh`, needs `jq`) shows the time, the account's email, and the directory and
git branch. `ExitPlanMode` is denied, so plan mode shows each plan as text and stops; leave it
with shift+tab.

#### Compound commands

Claude Code asks before `a && b` or `a | b` even when each part is allowed, and its own globs
miss a rule behind a wrapper such as `env` or `bash -c`.
`claude/hooks/compound-command-allow.py` gives every Bash call the matcher's verdict: it
refuses, asks or approves as Pi would, and says nothing when no rule decides, so Claude Code
decides as usual. Claude Code's own deny and ask rules still apply. It never approves a part it
cannot see, such as `$(...)`. If the hook fails, Claude Code blocks the call.
`test_compound_allow.py` lists what it must and must not approve.

## Skills

Call a skill by its name (in Claude Code, `/qux-porkbun list`), or ask in plain words ("add an
A record for www"). Each skill's `SKILL.md` says what it does; each script's `--help` gives its
full usage, rows and exit codes.

| Skill | For |
|---|---|
| [`/qux-porkbun`](#porkbun-dns) and `-create`, `-update`, `-delete`, `-list`, `-domain` | DNS records at Porkbun |
| [`/qux-forwardemail`](#forward-email) | Forward Email domains and aliases |
| [`/qux-mail-configure`](#mail-dns) | a domain's DNS for Fastmail or Forward Email |
| [`/qux-porkbun-eninesites`](#website-dns) | point a domain and `www` at a website host |
| [`/qux-aws-ses`](#aws-ses) | set a domain up to send through AWS SES |
| [`/qux-mail`](#mail), `/qux-mail-draft`, `/qux-mail-dmarc` | search, draft and send mail; rank DMARC reports |
| [`/linux-create-user`](#hosts-and-desktops) | create an account on a remote Linux host |
| [`/omarchy-display-sizing`](#hosts-and-desktops) | size an Omarchy desktop's display |

### How the tools behave

- **Dry run by default.** Without `--apply` a script prints what it would change and writes
  nothing. The skill shows you the rows and asks before it applies them.
- **Rows.** `ok` (already as asked), `CREATE`, `EDIT`, `DELETE`, `CONFLICT` (cannot be applied),
  `HELD` (waiting on a conflict), `FAILED` (refused by the service).
- **Exit codes.** `0` done or nothing to do; `1` changes pending or something wrong found; `2`
  refused (a bad argument, a missing credential, the service's API).
- **Credentials** live outside the repo, as `KEY=VALUE` files of mode 600; a tool refuses a file
  anyone else can read, and never prints a key.

| Service | File, or setup | Keys |
|---|---|---|
| Porkbun | `~/.config/porkbun/credentials`; another account in `~/.config/porkbun/credentials.d/NAME`, picked with `--account NAME` | `PORKBUN_API_KEY`, `PORKBUN_SECRET_API_KEY` |
| Forward Email | `~/.config/forwardemail/credentials` | `FORWARDEMAIL_API_KEY` |
| AWS SES | an AWS CLI profile in `~/.aws/`, passed as `--profile` or named in the sender config | |
| a remote host | your SSH config and keys; passwordless sudo on the host | |

    mkdir -p ~/.config/porkbun
    printf 'PORKBUN_API_KEY=pk1_...\nPORKBUN_SECRET_API_KEY=sk1_...\n' > ~/.config/porkbun/credentials
    chmod 600 ~/.config/porkbun/credentials

Porkbun also needs API access turned on for each domain (porkbun.com > Domain Management).

### Porkbun DNS

`/qux-porkbun` runs `qux-porkbun/porkbun.py <verb>`; the `-create` and other variants fix the
verb. Verbs: `create`, `update`, `delete` (one record), `list` (your domains), `domain` (a
name's records), `capture` (copy a domain's live records into Porkbun before moving its
nameservers), `history` and `restore` (undo to a restore point), `check` (Porkbun's preflight).
The procedure is `qux-porkbun/PROCEDURE.md`.

- A name holds one SPF and one DMARC record: an SPF `create` merges into the one there, and a
  second DMARC is a `CONFLICT` that `update --match v=DMARC1` replaces.
- Porkbun's placeholders (parking page, forwarding MX, its SPF) are left alone by `create`,
  `update` and `delete`, except that an SPF `create` replaces Porkbun's SPF; `capture` and
  `/qux-porkbun-eninesites` delete them.
- A key starting `pk1_sb_` runs on Porkbun's test system and can never change a real zone.

### Forward Email

`/qux-forwardemail` runs `forwardemail.py`: `create`, `update` or `delete` a `domain` or an
`alias`, `list` the account's domains, or show one `domain`. Other fields go in as `--set K=V`
(`forwardemail.py --help` lists them); `*@example.com` is the catch-all alias. It sets no DNS.

### Mail DNS

`/qux-mail-configure example.com --service fastmail --send` sets a domain's DNS at Porkbun for
`fastmail` or `forwardemail`: `--send` the records it sends with (SPF, DKIM), `--receive` its
MX; with neither it only reports. Replacing another mail host's MX, or a DMARC record that is
not gantry's (`v=DMARC1; p=reject; pct=100; rua=mailto:dmarc@<domain>`), needs `--force`. The
records each service needs are data in `qux-dns/records/`.

### Website DNS

`/qux-porkbun-eninesites example.com` points the domain and `www` at a website host with
`ALIAS` records (the script's default host, or `--to HOST`), replacing their web records and
keeping the apex's MX and TXT.

### AWS SES

`/qux-aws-ses example.com --profile NAME` creates or checks the domain's SES identity (2048-bit
Easy DKIM, MAIL FROM `hermes.<domain>`) and gives each record SES needs at Porkbun one row:
`CONFIRM` (matches), `CREATE` (missing), `PROMPT` (differs; nothing changes unless you say so),
or `ERROR` (missing, and nothing provides it). Without `--profile` only the Porkbun half runs.
A domain new to the sender config gets an entry with its profile line commented out, so
`/qux-mail` will not send from it until you set that line.

### Mail

`/qux-mail` runs `qux-mail/mail.py`. It reads a mail store on disk and sends through SES.

| Verb | Does |
|---|---|
| `search` | finds stored mail by `--from --to --cc --bcc --subject --after --before` or a Gmail-style `--query`; terms match whole words |
| `resolve <message-id>` | prints the stored `.eml`'s path |
| `pin <message-id>...` | locks the `.eml` with macOS's immutable flag (`--apply`); `--unpin` unlocks |
| `draft` | builds a draft and shows the exact bytes SES will send; `/qux-mail-draft` writes one for you |
| `send ID/EDIT` | shows that edit; with `--apply` sends it (only the newest edit, so what goes out is what you saw) |
| `delete ID`, `settle ID` | remove a draft; clear one whose send was cut off |
| `dmarc` | ranks DMARC reports: threats, then holes in your policy, then statistics; exits 1 on a recent high threat or high hole |
| `configure` | [mail DNS](#mail-dns) |

**Set up the paths.** Each comes from a flag or an environment variable; with neither, the verb
refuses and names both. Install sets them from `shared/env.json`, with `<agent>` replaced by
your `--agent` name; change them there.

| Variable | Flag | Holds | Default |
|---|---|---|---|
| `ENINE_MAIL_STORE` | `--store` | the mail store | `~/.data/mail` |
| `ENINE_MAIL_SENDERS` | `--senders` | the sender config | `~/.config/<agent>/senders.toml` |
| `ENINE_MAIL_DRAFTS` | `--drafts` | drafts | `~/.local/share/<agent>/drafts` |
| `ENINE_MAIL_SENT` | `--sent` | the sent log | `~/.local/share/<agent>/sent.jsonl` |
| `ENINE_MAIL_LOG` | `--log` | errors, crashes and refusals | `~/.local/state/qux-mail/log/qux-mail.log` |
| `ENINE_MAIL_IDENTITY` | | your own addresses, `{"owner_addresses": [...]}`, for other programs; nothing here reads it | `~/.config/<agent>/identity.json` |

**The store** is `<store>/<account>/messages/<YYYY>/<MM>/<stem>.eml`. Only wicket, a separate
mail-filing tool, writes to it (`wicket ingest --src FILE`); `/qux-mail` runs that when you ask
it to file a message.

**The sender config** is TOML, one entry per domain you send from; a missing setting comes from
`[defaults]`, and a domain not listed, or marked `deprecated = true`, is refused:

    [defaults]
    region = "us-east-1"
    bcc = "alice@example.com"

    [domains."example.com"]
    profile = "ses-example"        # the AWS profile that sends; no default
    reply_to = "alice@{domain}"
    list_unsubscribe = "alice@{domain}"  # optional: adds a List-Unsubscribe header to each draft

More in `mail.py --help` and `qux-mail/SKILL.md`: search syntax, draft folders and `settle`,
DMARC rules (`mail_dmarc.py`), the log format (`mail_log.py`), and `mail_eml.py`, a library for
reading `.eml` files.

### Hosts and desktops

- **`/linux-create-user [login@]host name`** creates one account over SSH: a person at uid 1000
  or above (bash, home, optional sudo, SSH keys from GitHub), or a service account below 1000
  (nologin, optional deploy key). It never renumbers an account.
- **`/omarchy-display-sizing`** sets an Omarchy desktop's scale, bar, GTK and Ghostty sizes to
  one set of targets, built for 27" iMacs. Run it over SSH as the desktop user; `--check` only
  audits.

## Commands

- **`/lint`** runs pylint and black in audit mode, reports what they find, and asks before
  fixing anything.
- **`/review`** reviews a Django project for bugs, flaws and quality issues, and runs
  benchmarks. It edits no code; it saves benchmark results in `.claude/benchmarks/`.

## Change or remove gantry

**To change it**, edit the checkout and run `./install` again. Command rules are in
`shared/permissions.json`, Claude Code's other settings in `claude/settings.json`, the agent
instructions in `shared/AGENTS.md`, the mail paths in `shared/env.json`. An edit made directly
to an installed file is replaced by the next install (`settings.json` and `CLAUDE.md` excepted,
as above), but is committed to the history first.

**To remove it**: there is no uninstall command. `git -C ~/.gantry/current ls-files` lists
every path install manages (`X` there is `~/.X`). Delete those, except
`~/.codex/hooks.json` and `~/.codex/config.toml`, where you remove only the gantry handler and
the block between `# >>> gantry` and `# <<< gantry`. Bring back a file you had before with
`git -C ~/.gantry/current show <commit>:<path>`. Delete `~/.gantry` last, since it holds the
history.

## Tests

    python3.14 -m unittest discover -p 'test_*.py'

The tests run against fakes of each service and a scratch home: they send nothing and read
none of your mail or configuration. Every address in them is a placeholder (`example.com`,
`alice`, `192.0.2.x`). Two skip themselves unless their tool is present: `test_pi_guard` needs
Node 22.18 or later, and `test_porkbun_sandbox`, the one test that reads a credential, runs
against Porkbun's sandbox when `~/.config/porkbun/credentials.d/sandbox` holds a `pk1_sb_` key.
