"""Tests for shared/hooks/guard.py, the shell-command guard Codex and Pi run.

Run: python3 -m unittest test_guard

The rules are the shipped shared/permissions.json. Each glob is turned into a command that
matches it, as test_compound_allow.py does, and the guard must answer deny for every deny
glob, ask for every ask glob, and allow for every allow glob no ask or deny glob covers.
"""

import json
import os
import subprocess
import sys
import unittest
from fnmatch import fnmatchcase
from pathlib import Path

ROOT = Path(__file__).resolve().parent
GUARD = ROOT / "shared" / "hooks" / "guard.py"
RULES = json.loads((ROOT / "shared" / "permissions.json").read_text())
# `git commit` spellings that skip the hooks through a short-option cluster, and spellings
# where the `n` is an option's value or no short option holds one. test_compound_allow reads both.
SKIPS_HOOKS = ("git commit -qn -m x", "git commit -an -m x", "git -C . commit -nq -m x",
               "git commit -q -n", "git commit -m x -qn",
               # the same cluster behind a wrapper, an assignment or sh -c
               "timeout 5 git commit -qn -m x", "FOO=1 git commit -qn -m x",
               "env git commit -qn -m x", 'sh -c "git commit -qn -m x"')
KEEPS_HOOKS = ("git commit -qm n", "git commit -qmn", "git commit -m -qn",
               "git commit --message -qn", 'git commit -m "fix n"', "git commit --no-edit -m x",
               "git commit -a -m x", "git commit -S -m x")


def sample(glob):
    """A command that matches `glob`: a trailing ` *` becomes ` x`, other `*` become `x` or go."""
    if glob.endswith(" *"):
        glob = glob[:-1] + "x"
    return glob.removesuffix("*").removeprefix("*").replace("*", "x")


def covered(command, globs):
    return any(fnmatchcase(command, g) or (g.endswith(" *") and command == g[:-2]) for g in globs)


def run(mode, event, guard=GUARD):
    return subprocess.run([str(guard), mode], input=json.dumps(event), capture_output=True,
                          text=True, check=False)


def pi(command):
    out = run("--pi", {"command": command})
    assert out.returncode == 0, out.stderr
    return json.loads(out.stdout)["decision"]


def codex(command):
    """"deny", or None when the hook says nothing."""
    out = run("--codex", {"tool_name": "Bash", "tool_input": {"command": command}})
    assert out.returncode == 0, out.stderr
    return json.loads(out.stdout)["hookSpecificOutput"]["permissionDecision"] if out.stdout else None


class Guard(unittest.TestCase):
    def test_every_deny_glob_is_denied(self):
        for glob in RULES["deny"]:
            command = sample(glob)
            with self.subTest(glob=glob, command=command):
                self.assertEqual(pi(command), "deny")
                self.assertEqual(codex(command), "deny")
                self.assertEqual(pi(f"ls && {command}"), "deny")

    def test_every_ask_glob_asks(self):
        for glob in RULES["ask"]:
            command = sample(glob)
            if covered(command, RULES["deny"]):
                continue
            with self.subTest(glob=glob, command=command):
                self.assertEqual(pi(command), "ask")
                self.assertIsNone(codex(command), "Codex asks through its sandbox, not the hook")

    def test_every_allow_glob_runs(self):
        for glob in RULES["allow"]:
            command = sample(glob)
            if covered(command, RULES["ask"] + RULES["deny"]):
                continue
            with self.subTest(glob=glob, command=command):
                self.assertEqual(pi(command), "allow")
                self.assertEqual(pi(f"{command} && {command}"), "allow")

    def test_deny_beats_ask_beats_allow(self):
        self.assertEqual(pi("python manage.py migrate"), "ask", "allowed `python manage.py *`, "
                         "asked `*manage.py migrate*`")
        self.assertEqual(pi("python manage.py flush"), "deny")

    def test_a_commit_runs_and_an_amend_asks(self):
        for command in ('git commit -m "fix: x"', "git -C ../wt commit -q -m y", "git commit -a"):
            with self.subTest(command=command):
                self.assertEqual(pi(command), "allow")
        for command in ("git commit --amend", "git commit --amend --no-edit", "git commit -a --am",
                        "git commit --ame -m y", "git commit --amen", "git -C ../wt commit --amend"):
            with self.subTest(command=command):
                self.assertEqual(pi(command), "ask")
        self.assertEqual(pi("git commit -n -m y"), "deny", "-n skips the hooks")

    def test_an_allow_rule_covers_only_the_command_it_names(self):
        # A glob's `*` spans words, so an allowed tool's dangerous options ask, and nothing may
        # sit between `git -C <dir>` and the subcommand an allow rule names.
        for command in ("git -C a -C b commit -m x", "git diff", "git log --oneline -3",
                        "git status --short", "find . -name '*.py'", "git log @{u}..HEAD"):
            with self.subTest(command=command):
                self.assertEqual(pi(command), "allow")
        for command in ("git -C . clean -fdx commit", "git -C . -c alias.x=!true x commit",
                        "git -c core.hookspath=/dev/null commit -m x", "git --config-env=a=B commit",
                        "find . -delete", "find . -exec rm {} +", "find . -execdir true {} +",
                        "find . -fprint out", "find . -fls out", "find . -ok rm {} +",
                        "pylint --init-hook=x a.py", "git difftool -y -x true HEAD~1",
                        "git diff --output=README.md", "git log --output=x -1",
                        "git commit-tree HEAD^{tree} -m x"):
            with self.subTest(command=command):
                self.assertEqual(pi(command), "ask")

    def test_every_spelling_that_skips_the_hooks_is_denied(self):
        for command in ("git commit --no-veri -m x", "git -C . commit --no-verif -m x",
                        "git send-pack origin HEAD:refs/heads/x", "git commit -n -m y"):
            with self.subTest(command=command):
                self.assertEqual(pi(command), "deny")

    def test_a_short_option_cluster_holding_n_skips_the_hooks(self):
        for command in SKIPS_HOOKS:
            with self.subTest(command=command):
                self.assertEqual(pi(command), "deny")
                self.assertEqual(codex(command), "deny")
                self.assertEqual(pi(f"ls && {command}"), "deny")
        for command in KEEPS_HOOKS:
            with self.subTest(command=command):
                self.assertEqual(pi(command), "allow", "the n is a value, or no n is a short option")
        out = run("--pi", {"command": "git commit -qn -m x"})
        self.assertIn("`-qn` holds -n, which skips the hooks", json.loads(out.stdout)["reason"])

    def test_text_the_shell_expands_is_unreadable(self):
        # Read literally, these pass the rules; bash turns each into something else.
        for command in ("git commit {-n,-q} -m x", "git commit $'-\\x6e' -m x",
                        "git commit ${u:--n} -m x", "git diff $X", 'git commit -m "costs $5"',
                        "find . -del{ete,} "):
            with self.subTest(command=command):
                self.assertEqual(pi(command), "ask")
        for command in ("git commit -m 'a $b {c,d}'", 'git commit -m "a \\$b"'):
            with self.subTest(command=command):
                self.assertEqual(pi(command), "allow")

    def test_every_push_is_denied(self):
        for command in ("git push", "git push origin feat/x", "git push -u origin HEAD",
                        "git -C ../wt push", "git -c push.default=current push",
                        "env git push", "env -i git push origin x", "command git push",
                        'bash -c "git push origin x"', "ls && git push", "gh repo sync"):
            with self.subTest(command=command):
                self.assertEqual(pi(command), "deny")
                self.assertEqual(codex(command), "deny")

    def test_a_gh_api_call_that_can_write_is_denied(self):
        for command in ("gh api repos/o/r/git/refs -f ref=refs/heads/x -f sha=abc",
                        "gh api -X PATCH repos/o/r/git/refs/heads/main -F force=true",
                        "gh api repos/o/r/contents/a.txt -XPUT --input body.json",
                        "gh api --method=DELETE repos/o/r/git/refs/heads/x",
                        "gh api repos/o/r/merges --raw-field base=main --field head=x",
                        "gh api graphql -f query=@mutation.graphql", "env gh api -X POST x"):
            with self.subTest(command=command):
                self.assertEqual(pi(command), "deny")
                self.assertEqual(codex(command), "deny")
        for command in ('gh api -H "Accept: application/vnd.github.raw" repos/o/r/contents/a.md',
                        "gh api repos/o/my-foo/branches/main", "gh api 'repos/o/r/pulls?state=all'"):
            with self.subTest(command=command):
                self.assertEqual(pi(command), "ask", "a read is not denied")

    def test_no_rule_asks(self):
        self.assertEqual(pi("bash x.sh"), "ask")
        self.assertEqual(pi(""), "ask")

    def test_a_command_it_cannot_read_asks_or_is_denied(self):
        self.assertEqual(pi("ls $(whoami)"), "ask")
        self.assertEqual(pi("ls 'unclosed"), "ask")
        self.assertEqual(pi("ls > out.txt"), "ask")
        self.assertEqual(pi("echo $(git push --no-verify)"), "deny")
        self.assertEqual(codex("x=$(git commit -n -m y)"), "deny")

    def assert_denied(self, *commands):
        for command in commands:
            with self.subTest(command=command):
                self.assertEqual(pi(command), "deny")
                self.assertEqual(codex(command), "deny")

    # A deny rule applies to the command a wrapper or prefix runs (permissions.unwrap).
    def test_a_process_wrapper_does_not_hide_a_denied_command(self):
        self.assert_denied("timeout 5 git commit -n -m x", "timeout -s KILL 5 gh pr merge 1",
                           "nice git commit -n -m x", "nice -n 5 gh repo sync",
                           "nohup gh pr merge 1", "stdbuf -oL git commit -n -m x",
                           "time -p git commit -n -m x")

    def test_a_builtin_that_runs_a_command_does_not_hide_it(self):
        self.assert_denied("command git commit -n -m x", "builtin exec gh pr merge 1",
                           "exec -a x git commit -n -m x")

    def test_env_and_assignments_do_not_hide_a_denied_command(self):
        self.assert_denied("env git commit -n -m x", "env -i -u B A=1 gh pr merge 1",
                           "A=1 git commit -n -m x", "A=1 B=2 gh gist create x")

    def test_a_privilege_wrapper_does_not_hide_a_denied_command(self):
        self.assert_denied("sudo git commit -n -m x", "sudo -u root -E gh pr merge 1",
                           "doas git commit -n -m x")

    def test_xargs_does_not_hide_a_denied_command(self):
        self.assert_denied("xargs git commit -n -m x", "xargs -0 -n 1 gh pr merge")
        self.assertEqual(pi("xargs ls"), "ask", "xargs adds words no rule sees")

    def test_shell_text_is_read_as_commands(self):
        self.assert_denied("eval git commit -n -m x", "sh -c 'git commit -n -m x'",
                           "bash -ec 'ls && git  commit -n -m x'", "bash -c 'gh pr merge 1'")

    def test_reserved_words_do_not_hide_a_denied_command(self):
        self.assert_denied("! git commit -n -m x", "{ gh pr merge 1; }",
                           "if true; then git commit -n -m x; fi",
                           "while false; do gh repo sync; done")

    def test_a_path_does_not_hide_a_denied_command(self):
        self.assert_denied("/usr/bin/git commit -n -m x", "/opt/homebrew/bin/gh pr merge 1",
                           "/usr/bin/git push", "/usr/bin/env git commit -n -m x")

    def test_git_options_before_the_subcommand_do_not_hide_it(self):
        self.assert_denied("git --no-pager push", "git -P commit -n -m x",
                           "git --git-dir=.git commit -n -m x", "git --work-tree . push")

    def test_a_leading_redirect_does_not_hide_a_denied_command(self):
        self.assert_denied("2>/dev/null git commit -n -m x", ">/dev/null 2>&1 gh pr merge 1")

    def test_wrappers_nest(self):
        self.assert_denied("sudo env A=1 nice -n 5 timeout 5 git commit -n -m x",
                           "command nohup bash -c 'eval gh pr merge 1'")

    def test_a_wrapper_it_cannot_read_is_denied_or_asks(self):
        self.assert_denied("timeout --bogus 5 git commit -n -m x", "env -S 'gh pr merge 1'",
                           "caffeinate -i git commit -n -m x", "ssh host gh pr merge 1")
        for command in ("timeout --bogus 5 ls", "caffeinate -i ls", "sudo -h ls"):
            with self.subTest(command=command):
                self.assertEqual(pi(command), "ask")

    def test_an_ask_rule_applies_through_a_wrapper(self):
        for command in ("timeout 5 git reset --hard", "A=1 git rebase main",
                        "nice find . -delete", "sudo python manage.py migrate"):
            with self.subTest(command=command):
                self.assertEqual(pi(command), "ask")
                self.assertIsNone(codex(command))

    def test_a_wrapper_is_allowed_only_when_it_and_what_it_runs_are(self):
        rules = {"allow": ["ls", "timeout", "xargs"], "ask": ["git reset"],
                 "deny": ["git commit -n"]}
        cases = {"timeout 5 ls": "allow", "timeout 5 cat x": "ask",
                 "timeout 5 git reset --hard": "ask", "timeout 5 git commit -n": "deny",
                 "nice ls": "ask", "A=1 ls": "ask", "xargs ls": "ask"}
        sys.path.insert(0, str(GUARD.parent))
        from permissions import classify  # pylint: disable=import-outside-toplevel
        for command, decision in cases.items():
            with self.subTest(command=command):
                self.assertEqual(classify(command, **rules)[0], decision)

    def test_git_dir_is_read_as_git_in_text_it_cannot_read(self):
        # No rule names `git -C`: the matcher reads `git -C <dir>` as `git` on words and on the
        # text of a command or wrapper it cannot read, quoted dirs and repeats included.
        self.assert_denied("ssh h git -C d push", "ssh h git -C '/a b' push",
                           'git -C "$d" -C b commit -n -m x', 'ssh h "gh pr" merge 1')
        self.assertEqual(pi('git -C "$d" reset --hard'), "ask")
        self.assertIsNone(codex('git -C "$d" reset --hard'))
        # A read-only log that searches for the word is not a push.
        self.assertNotEqual(pi("timeout 5 git -C d log --grep push -3"), "deny")
        self.assertIsNone(codex("timeout 5 git -C d log --grep push -3"))

    def test_codex_list_commands_are_read(self):
        out = run("--codex", {"tool_input": {"command": ["bash", "-lc", "git push --force"]}})
        self.assertIn('"deny"', out.stdout)

    def test_any_failure_exits_2(self):
        for mode, stdin in (("--pi", "not json"), ("--codex", "{}"), ("--bogus", "{}")):
            with self.subTest(mode=mode):
                out = subprocess.run([str(GUARD), mode], input=stdin, capture_output=True,
                                     text=True, check=False)
                self.assertEqual(out.returncode, 2)
                self.assertEqual(out.stdout, "")

    def test_the_codex_hook_command_blocks_when_the_guard_is_missing(self):
        hook = json.loads((ROOT / "codex" / "hooks.json").read_text())
        command = hook["hooks"]["PreToolUse"][0]["hooks"][0]["command"]
        out = subprocess.run(["sh", "-c", command], input="{}", capture_output=True, text=True,
                             env={"HOME": "/nonexistent", "PATH": os.environ["PATH"]}, check=False)
        self.assertEqual(out.returncode, 2)


if __name__ == "__main__":
    unittest.main()
