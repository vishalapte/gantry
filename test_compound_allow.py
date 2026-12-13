"""Tests for claude/hooks/compound-command-allow.py. Run: python3 -m unittest test_compound_allow

The rules come from shared/permissions.json, which ./install renders into settings.json as
`Bash(...)` rules. Set SETTINGS=~/.claude/settings.json to test the installed copy instead.
The hook reads gantry's matcher from ~/.gantry/hooks; each run links that to shared/hooks. Each `Bash(...)` rule is
turned into a command that matches it (`ls *` becomes `ls x`), and the test checks:

- every allow rule: `x && x` is approved;
- every allow rule ending in ` *`: the bare command (`ls`) is covered too, as in Claude Code;
- every ask and deny rule: `<allowed command> && <this command>` gets "ask" or "deny" from the
  hook. The same rule is added to `allow` for this check, so the only thing that can stop
  approval is the hook reading `ask` and `deny`.

The hook says nothing when no rule decides a command, and Claude Code decides as it would
without it. When the matcher is missing, the hook fails and settings.json makes Claude Code
block the call.

PARSER_APPROVED and PARSER_LEFT_TO_CLAUDE_CODE list commands whose answer does not depend on
the rules: pipes and `2>&1` the hook must approve, and `$(...)`, redirects to files, heredocs
and unclosed quotes it must never approve. README.md points here rather than repeating them.
"""

import json
import os
import subprocess
import tempfile
import unittest
from fnmatch import fnmatchcase
from pathlib import Path

from test_guard import KEEPS_HOOKS, SKIPS_HOOKS

ROOT = Path(__file__).resolve().parent
HOOK = Path(os.environ.get("HOOK", ROOT / "claude" / "hooks" / "compound-command-allow.py"))
MATCHER = ROOT / "shared" / "hooks"
if "SETTINGS" in os.environ:
    SETTINGS = Path(os.environ["SETTINGS"]).expanduser()
    PERMISSIONS = json.loads(SETTINGS.read_text())["permissions"]
else:
    SETTINGS = ROOT / "shared" / "permissions.json"
    PERMISSIONS = {key: [f"Bash({glob})" for glob in globs]
                   for key, globs in json.loads(SETTINGS.read_text()).items()}
NOT_ALLOWED = "no-rule-allows-this"


def bash(key):
    """The glob inside every `Bash(...)` rule under `permissions.<key>`."""
    return [r[5:-1] for r in PERMISSIONS.get(key, []) if r.startswith("Bash(") and r.endswith(")")]


def sample(glob):
    """A command that matches `glob`, by construction: a trailing ` *` becomes ` x`, any other
    trailing or leading `*` matches nothing, and an inner `*` becomes `x`."""
    if glob.endswith(" *"):
        glob = glob[:-1] + "x"
    return glob.removesuffix("*").removeprefix("*").replace("*", "x")


def covered(command, globs):
    """The first glob `command` matches, reading `ls *` as covering a bare `ls`, or None."""
    return next((g for g in globs if fnmatchcase(command, g)
                 or (g.endswith(" *") and command == g[:-2])), None)


ALLOW, DENY = bash("allow"), bash("deny")
STOP = bash("ask") + DENY
ARGS = [g for g in ALLOW if g.endswith(" *") and not covered(sample(g), STOP)]
assert len(ARGS) >= 2, f"{SETTINGS} needs two allow rules ending in ` *` for the parser cases"
A, B = sample(ARGS[0]), sample(ARGS[1])
A_WORD = ARGS[0][:-2]

PARSER_APPROVED = [
    (f"{A} && {B}", "both parts allowed"),
    (f"{A} | {B}", "a pipe; both parts allowed"),
    (f"{A}; {B}", "both parts allowed"),
    (f"{A} 2>&1 | {B}", "`2>&1` only merges error output into normal output"),
    (f"{A} >/dev/null && {B}", "output thrown away, no file written"),
    (f"{A} 'a && b > c $(d)' && {B}", "inside single quotes, `&&`, `>` and `$(` are text"),
    (f'{A} "it\'s here" && {B}', "an apostrophe inside double quotes is text"),
    (f"{A} # && {NOT_ALLOWED}", "a `#` that starts a word begins a comment, which never runs"),
    (f"{A} '$x {{a,b}}' && {B}", "inside single quotes, `$` and braces are text"),
]

PARSER_LEFT_TO_CLAUDE_CODE = [
    (f"{A} && {NOT_ALLOWED}", "one part has no allow rule"),
    (f"{A_WORD}of && {B}", f"`{ARGS[0]}` does not cover `{A_WORD}of`"),
    (f"{A} $({NOT_ALLOWED})", "`$(...)` runs a second command no rule was checked against"),
    (f'{A} "$({NOT_ALLOWED})"', "`$(...)` still runs inside double quotes"),
    (f"{A} `{NOT_ALLOWED}`", "a backtick is the older spelling of `$(...)`"),
    (f"{A} <({NOT_ALLOWED})", "`<(...)` runs a command too"),
    (f"({NOT_ALLOWED}) && {A}", "parentheses run a command in a subshell"),
    (f"{A} > out.txt", "writes a file"),
    (f"{A} >> out.txt", "writes a file"),
    (f"{A} < f", "reads a file"),
    (f"{A} <<EOF\nb\nEOF", "a heredoc"),
    (f"{A} & {NOT_ALLOWED}", f"a single `&` starts `{NOT_ALLOWED}` as a second command"),
    (f"{A}\n{NOT_ALLOWED}", "a new line starts a new command"),
    (f"{A} a#b; {NOT_ALLOWED}", "a `#` inside a word is not a comment, so the second part runs"),
    (f'{A} "#"; {NOT_ALLOWED}', "a quoted `#` is not a comment either"),
    (f"{A} a\\ #b; {NOT_ALLOWED}", "`\\ ` makes the space part of the word, so this `#` is inside it"),
    (f"{A} ${{#x}}; {NOT_ALLOWED}", "`${#x}` is a length, not a comment"),
    (f"{A} it's && {B}", "the quote is never closed"),
    (f"{A} $x && {B}", "`$x` becomes words the rules never saw"),
    (f'{A} "$x" && {B}', "`$x` still expands inside double quotes"),
    (f"{A} {{a,b}} && {B}", "a brace expansion becomes words the rules never saw"),
]


def run(command, permissions=PERMISSIONS, matcher=True):
    """The hook's process for `command` under `permissions`. With matcher=False,
    ~/.gantry/hooks/permissions.py is missing."""
    with tempfile.TemporaryDirectory() as scratch:
        home = Path(scratch)
        (home / ".claude").mkdir()
        if matcher:
            (home / ".gantry").mkdir()
            (home / ".gantry" / "hooks").symlink_to(MATCHER)
        (home / ".claude" / "settings.json").write_text(json.dumps({"permissions": permissions}))
        return subprocess.run(
            [str(HOOK)], input=json.dumps({"tool_input": {"command": command}, "cwd": str(home)}),
            env={"HOME": str(home), "PATH": os.environ["PATH"]}, capture_output=True, text=True,
            check=False)


def expected(glob):
    """The hook's decision for a command an ask or deny glob matches."""
    return "deny" if glob in DENY else "ask"


class CompoundAllow(unittest.TestCase):
    def decide(self, command, permissions=PERMISSIONS):
        """The hook's decision for `command` under `permissions`: "allow", "ask" or "deny",
        or None when it says nothing."""
        out = run(command, permissions)
        self.assertEqual(out.returncode, 0, out.stderr)
        self.assertEqual(out.stderr, "", "the hook must not crash, even when it has no answer")
        return json.loads(out.stdout)["hookSpecificOutput"]["permissionDecision"] if out.stdout.strip() else None

    def test_every_allow_rule(self):
        for glob in ALLOW:
            command = sample(glob)
            shadow = covered(command, STOP)
            with self.subTest(rule=glob, command=command, shadowed_by=shadow):
                self.assertEqual(self.decide(f"{command} && {command}"),
                                 expected(shadow) if shadow else "allow")

    def test_every_allow_rule_covers_the_bare_command(self):
        for glob in ALLOW:
            bare = glob[:-2]
            if not glob.endswith(" *") or covered(bare, STOP):
                continue
            with self.subTest(rule=glob, command=bare):
                self.assertEqual(self.decide(f"{bare} && {A}"), "allow")

    def test_every_ask_and_deny_rule(self):
        vetoed = {**PERMISSIONS, "allow": PERMISSIONS.get("allow", []) + [f"Bash({g})" for g in STOP]}
        for glob in STOP:
            command = sample(glob)
            with self.subTest(rule=glob, command=command):
                self.assertEqual(self.decide(f"{A} && {command}", vetoed), expected(glob))

    def test_parser_approved(self):
        for command, why in PARSER_APPROVED:
            with self.subTest(command=command, why=why):
                self.assertEqual(self.decide(command), "allow")

    def test_without_the_matcher_the_hook_blocks(self):
        out = run(f"{A} && {B}", matcher=False)
        self.assertNotEqual(out.returncode, 0, "a hook that cannot judge must fail, not pass")
        self.assertEqual(out.stdout, "")
        self.assertEqual(self.decide(f"{A} && {B}"), "allow")
        # Claude Code blocks the call when the hook fails only if settings.json says so.
        entries = json.loads((ROOT / "claude" / "settings.json").read_text())["hooks"]["PreToolUse"]
        ours = [h for e in entries for h in e["hooks"] if h["command"].endswith(HOOK.name)]
        self.assertEqual([h.get("onFailure") for h in ours], ["block"])

    def test_an_allowed_wrapper_vouches_only_for_itself(self):
        # With `timeout *` allowed, `timeout 5 x` is approved only when `x` is allowed too, and
        # an ask or deny rule for `x` still stops it. xargs adds words from its input, so it is
        # never approved.
        wrapped = {**PERMISSIONS, "allow": PERMISSIONS.get("allow", []) + ["Bash(timeout *)",
                                                                           "Bash(xargs *)"]}
        self.assertEqual(self.decide(f"timeout 5 {A} && {B}", wrapped), "allow")
        for command in [f"timeout 5 {NOT_ALLOWED}", f"xargs {A}"]:
            with self.subTest(command=command):
                self.assertIsNone(self.decide(f"{A} && {command}", wrapped))
        for glob in STOP:
            command = f"timeout 5 {sample(glob)}"
            with self.subTest(command=command):
                self.assertEqual(self.decide(f"{A} && {command}", wrapped), expected(glob))

    def test_a_short_option_cluster_holding_n_is_denied(self):
        # Claude Code's own rule `git commit *` allows these; only the hook's deny stops them.
        allowed = {**PERMISSIONS, "allow": PERMISSIONS.get("allow", []) + ["Bash(git commit *)"]}
        for command in SKIPS_HOOKS:
            with self.subTest(command=command):
                self.assertEqual(self.decide(command, allowed), "deny")
                self.assertEqual(self.decide(f"{A} && {command}", allowed), "deny")
        for command in KEEPS_HOOKS:
            with self.subTest(command=command):
                self.assertEqual(self.decide(command, allowed), "allow")

    def test_git_dir_is_read_as_git(self):
        # Claude Code refused this read-only command when a `git -C * push*` rule matched
        # across words. No rule may start `git -C`, and the hook approves it.
        command = "git -C . log --grep push -3"
        self.assertIsNone(covered(command, STOP), "a rule read as Claude Code reads it matches")
        self.assertEqual(self.decide(command), "allow")
        self.assertEqual([g for g in STOP if g.startswith("git -C ")], [])
        # A `git -C` it cannot read still asks or is refused, through the hook.
        self.assertEqual(self.decide('git -C "$d" reset --hard'), "ask")
        self.assertEqual(self.decide('git -C "$d" push origin main'), "deny")

    def test_a_wrapper_claude_code_cannot_read_still_gets_the_rules(self):
        # Claude Code's own globs miss these; the hook decides as Pi does.
        for command, decision in (("env gh pr merge 1", "deny"),
                                  ("bash -c 'gh pr merge 1'", "deny"),
                                  ("env git reset --hard HEAD~1", "ask"),
                                  ("git --no-pager reset --hard HEAD~1", "ask"),
                                  ("bash -c 'git reset --hard HEAD~1'", "ask")):
            with self.subTest(command=command):
                self.assertEqual(self.decide(command), decision)

    def test_what_no_rule_decides_is_left_to_claude_code(self):
        # An undecided part must not be read as allowed, alone or inside `sh -c`.
        with_sh = {**PERMISSIONS, "allow": PERMISSIONS.get("allow", []) + ["Bash(sh *)"]}
        for command, permissions in ((f"{A} && {NOT_ALLOWED}", PERMISSIONS),
                                     (f"sh -c '{NOT_ALLOWED}'", with_sh),
                                     (f"sh -c '{A} && {NOT_ALLOWED}'", with_sh)):
            with self.subTest(command=command):
                self.assertIsNone(self.decide(command, permissions))
        self.assertEqual(self.decide(f"sh -c '{A} && {B}'", with_sh), "allow")

    def test_parser_left_to_claude_code(self):
        for command, why in PARSER_LEFT_TO_CLAUDE_CODE:
            with self.subTest(command=command, why=why):
                self.assertIsNone(self.decide(command))


if __name__ == "__main__":
    unittest.main()
