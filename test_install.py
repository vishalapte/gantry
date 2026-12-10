"""Tests for ./install. Run: python3 -m unittest test_install

Every run installs into a scratch HOME, so no real harness directory is touched.
"""

import json
import os
import shutil
import subprocess
import tempfile
import tomllib
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parent
PATHS = ("ENINE_MAIL_IDENTITY", "ENINE_MAIL_SENDERS", "ENINE_MAIL_DRAFTS", "ENINE_MAIL_SENT")
GUARD = '"$HOME/.gantry/hooks/guard.py" --codex || exit 2'


class Install(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.home = Path(tmp.name)
        self.claude = self.home / ".claude"
        self.codex = self.home / ".codex"
        self.pi = self.home / ".pi" / "agent"
        self.gantry = self.home / ".gantry"
        self.settings = self.claude / "settings.json"

    def run_install(self, *args, root=ROOT):
        env = dict(os.environ, HOME=str(self.home))
        return subprocess.run([str(root / "install"), *args], env=env, stdin=subprocess.DEVNULL,
                              capture_output=True, text=True, check=False)

    def install(self, *args):
        result = self.run_install("--agent", "alice", *args)
        self.assertEqual(result.returncode, 0, result.stderr)
        return result

    def test_the_shipped_env_holds_the_placeholder(self):
        env = json.loads((ROOT / "shared" / "env.json").read_text())
        for key in PATHS:
            self.assertIn("/<agent>/", env[key])

    def test_the_agent_name_replaces_the_placeholder_everywhere(self):
        self.install()
        settings = json.loads(self.settings.read_text())
        self.assertEqual(settings["env"]["ENINE_MAIL_IDENTITY"], "~/.config/alice/identity.json")
        self.assertEqual(settings["env"]["ENINE_MAIL_SENT"], "~/.local/share/alice/sent.jsonl")
        self.assertEqual(json.loads((self.gantry / "env.json").read_text()), settings["env"])
        codex = tomllib.loads((self.codex / "config.toml").read_text())
        self.assertEqual(codex["shell_environment_policy"]["set"], settings["env"])
        for path in (self.settings, self.gantry / "env.json", self.codex / "config.toml"):
            self.assertNotIn("<agent>", path.read_text())

    def test_settings_hold_every_shell_rule_as_bash(self):
        self.install()
        rules = json.loads(self.settings.read_text())["permissions"]
        shell = json.loads((ROOT / "shared" / "permissions.json").read_text())
        claude = json.loads((ROOT / "claude" / "settings.json").read_text())["permissions"]
        for key in ("allow", "ask", "deny"):
            self.assertEqual(rules[key], claude[key] + [f"Bash({g})" for g in shell[key]])

    def test_every_harness_reads_the_one_agents_md(self):
        self.install()
        shared = self.gantry / "AGENTS.md"
        self.assertEqual(shared.read_bytes(), (ROOT / "shared" / "AGENTS.md").read_bytes())
        self.assertEqual(os.readlink(self.codex / "AGENTS.md"), str(shared))
        self.assertEqual(os.readlink(self.pi / "AGENTS.md"), str(shared))
        self.assertIn("@~/.gantry/AGENTS.md\n", (self.claude / "CLAUDE.md").read_text())
        self.assertIn("<!-- RACECAR -->", (self.claude / "CLAUDE.md").read_text())

    def test_skills_live_in_agents_and_claude_links_them(self):
        self.install()
        for skill in (ROOT / "shared" / "skills").iterdir():
            real = self.home / ".agents" / "skills" / skill.name
            with self.subTest(skill=skill.name):
                self.assertTrue((real / "SKILL.md").is_file())
                self.assertFalse(real.is_symlink())
                self.assertEqual(os.readlink(self.claude / "skills" / skill.name), str(real))
        self.assertTrue((self.claude / "skills" / "qux-mail" / "mail.py").is_file())

    def test_git_hooks_reach_claude_through_a_link(self):
        self.install()
        self.assertEqual(os.readlink(self.claude / "git-hooks"), str(self.gantry / "git-hooks"))
        self.assertTrue((self.claude / "git-hooks" / "pre-push").is_file())

    def test_a_second_run_changes_nothing(self):
        self.install()
        self.assertIn("already match", self.install().stdout)

    def test_another_name_changes_only_the_rendered_env(self):
        self.install()
        result = self.run_install("--agent", "bob", "--dry-run")
        changed = sorted(line.split()[-1] for line in result.stdout.splitlines()
                         if "would replace" in line)
        self.assertEqual(changed, sorted(str(p) for p in (
            self.settings, self.gantry / "env.json", self.codex / "config.toml",
            self.gantry / "claude" / "settings.json")))

    def add_others(self):
        """Add to settings.json and CLAUDE.md as another repo's install would; their bytes."""
        settings = json.loads(self.settings.read_text())
        settings["env"]["OTHER"] = "1"
        settings["permissions"]["allow"].append("Bash(other:*)")
        self.settings.write_text(json.dumps(settings))
        with (self.claude / "CLAUDE.md").open("a") as md:
            md.write("@OTHER.md\n")
        return self.settings.read_bytes(), (self.claude / "CLAUDE.md").read_bytes()

    def test_what_other_installs_add_stays_while_gantrys_part_is_unchanged(self):
        self.install()
        added = self.add_others()
        self.assertIn("already match", self.install().stdout)
        self.assertEqual((self.settings.read_bytes(), (self.claude / "CLAUDE.md").read_bytes()),
                         added)

    def test_a_changed_part_is_written_whole(self):
        self.install()
        self.add_others()
        for name in ("settings.json", "CLAUDE.md"):
            (self.gantry / "claude" / name).write_text("older")
        self.install()
        self.assertEqual(self.settings.read_bytes(), (self.gantry / "claude" / "settings.json")
                         .read_bytes())
        self.assertEqual((self.claude / "CLAUDE.md").read_bytes(),
                         (ROOT / "claude" / "CLAUDE.md").read_bytes())

    def test_no_name_without_a_terminal_is_refused(self):
        result = self.run_install()
        self.assertEqual(result.returncode, 2)
        self.assertIn("--agent NAME", result.stderr)
        self.assertFalse(self.claude.exists())

    def test_a_bad_name_is_refused(self):
        for name in ("../x", "a/b", "A", "a b", "-x", ""):
            with self.subTest(name=name):
                self.assertEqual(self.run_install("--agent", name).returncode, 2)
                self.assertFalse(self.claude.exists())

    def test_a_dry_run_writes_nothing(self):
        self.install("--dry-run")
        self.assertEqual(sorted(p.name for p in self.home.iterdir()), [])

    def history(self, *args):
        """git's output for `args` on the install history."""
        return subprocess.run(["git", "-C", str(self.gantry / "current"), *args],
                              capture_output=True, text=True, check=True).stdout

    def test_an_old_real_skill_dir_and_git_hooks_are_saved_then_linked(self):
        old_skill = self.claude / "skills" / "qux-mail"
        old_skill.mkdir(parents=True)
        (old_skill / "mail.py").write_text("old")
        (old_skill / "__pycache__").mkdir()
        (old_skill / "__pycache__" / "mail.cpython-314.pyc").write_text("old")
        (self.claude / "git-hooks").mkdir()
        (self.claude / "git-hooks" / "pre-push").write_text("old")
        self.install()
        self.assertTrue(old_skill.is_symlink())
        self.assertTrue((self.claude / "git-hooks").is_symlink())
        self.assertEqual(self.history("show", "HEAD~1:claude/skills/qux-mail/mail.py"), "old")
        self.assertEqual(self.history("show", "HEAD~1:claude/git-hooks/pre-push"), "old")
        self.assertNotIn("__pycache__", self.history("log", "--name-only", "--format="))

    def test_an_edit_to_any_shipped_file_is_in_the_history(self):
        keys = self.claude / "keybindings.json"
        keys.parent.mkdir()
        keys.write_text("mine")
        self.install()
        self.assertEqual(keys.read_bytes(), (ROOT / "claude" / "keybindings.json").read_bytes())
        self.assertEqual(self.history("show", "HEAD~1:claude/keybindings.json"), "mine")
        self.assertRegex(self.history("log", "-1", "--format=%s", "HEAD~1"),
                         r"^\d{4}-\d{2}-\d{2} \d{2}:\d{2}:\d{2}$")
        self.assertIn("-mine", self.history("show", "HEAD"))  # what this install changed
        self.assertFalse((self.gantry / "backups").exists())
        self.assertEqual((self.gantry / "current").stat().st_mode & 0o777, 0o700)

    def test_a_run_that_changes_nothing_commits_nothing(self):
        self.install()
        self.assertEqual(self.history("rev-list", "--count", "HEAD"), "1\n")  # what it wrote
        self.assertEqual(self.history("log", "-1", "--format=%an <%ae>|%cn <%ce>").strip(),
                         "Vishal Apte <gantry@xcv.org>|Vishal Apte <gantry@xcv.org>")
        self.install()
        self.assertEqual(self.history("rev-list", "--count", "HEAD"), "1\n")

    def test_the_install_commit_holds_what_listed_installs_changed(self):
        script = self.home / "other-install"
        self.gantry.mkdir()
        (self.gantry / "installs").write_text(f"{script}\n")
        for code in (0, 3):  # whatever the listed install exits
            with self.subTest(code=code):
                script.write_text(f'#!/bin/sh\necho "@OTHER-{code}.md" >> "{self.claude / "CLAUDE.md"}"\n'
                                  f"exit {code}\n")
                script.chmod(0o755)
                self.assertEqual(self.run_install("--agent", "alice").returncode, code)
                self.assertTrue(self.history("show", "HEAD:claude/CLAUDE.md").endswith(f"@OTHER-{code}.md\n"))
                self.assertEqual(self.history("status", "--short"), "")

    def test_the_message_names_the_checkout_only_when_it_is_committed(self):
        copy = self.home / "src"
        listed = subprocess.run(["git", "ls-files", "-co", "--exclude-standard", "-z"], cwd=ROOT,
                                capture_output=True, text=True, check=True).stdout.split("\0")
        for rel in filter(None, listed):
            if (ROOT / rel).is_file():
                (copy / rel).parent.mkdir(parents=True, exist_ok=True)
                shutil.copy2(ROOT / rel, copy / rel)
        git = ["git", "-C", str(copy), "-c", "user.name=t", "-c", "user.email=t@example.org"]
        for step in (["init", "-q"], ["add", "-A"], ["commit", "-q", "-m", "test: a copy of the checkout"]):
            subprocess.run(git + step, capture_output=True, check=True)
        sha = subprocess.run(git + ["rev-parse", "--short", "HEAD"], capture_output=True, text=True,
                             check=True).stdout.strip()
        when = r"\d{4}-\d{2}-\d{2} \d{2}:\d{2}:\d{2}"
        keys = self.claude / "keybindings.json"
        for edit, expected in ((None, rf"{sha} \| {when}"), ("README.md", when)):
            if edit:
                (copy / edit).write_text("changed")
            keys.parent.mkdir(exist_ok=True)
            keys.write_text(f"mine {edit}")
            result = self.run_install("--agent", "alice", root=copy)
            self.assertEqual(result.returncode, 0, result.stderr)
            self.assertRegex(self.history("log", "-1", "--format=%s").strip(), rf"^{expected}$")

    def test_no_history_means_nothing_is_written(self):
        self.gantry.mkdir()
        (self.gantry / "current").write_text("not a directory")
        keys = self.claude / "keybindings.json"
        keys.parent.mkdir()
        keys.write_text("mine")
        result = self.run_install("--agent", "alice")
        self.assertEqual(result.returncode, 1)
        self.assertIn("refused: could not save the files it replaces", result.stderr)
        self.assertEqual(keys.read_text(), "mine")
        self.assertEqual(sorted(p.name for p in self.claude.iterdir()), ["keybindings.json"])

    def test_the_history_sees_nothing_in_home_but_its_copies(self):
        for rel in ("Library/secret.txt", "Documents/x"):
            (self.home / rel).parent.mkdir(parents=True)
            (self.home / rel).write_text("not managed")
        self.install()
        keys = self.claude / "keybindings.json"
        keys.write_text("mine")
        self.install()
        self.assertEqual(self.history("status", "--short", "--ignored", "--untracked-files=all"), "")
        stored = self.history("log", "--name-only", "--format=")
        self.assertIn("claude/keybindings.json", stored)
        for name in ("Library", "Documents", "secret.txt"):
            self.assertNotIn(name, stored)
        self.assertEqual(sorted(p.name for p in (self.gantry / "current").iterdir()),
                         [".git", "agents", "claude", "codex", "gantry", "pi"])

    def test_a_dot_folder_is_stored_without_its_dot(self):
        self.install()
        stored = self.history("ls-files").splitlines()
        self.assertIn("claude/settings.json", stored)
        self.assertIn("gantry/env.json", stored)
        self.assertTrue(any(name.startswith("agents/skills/") for name in stored))
        self.assertEqual([name for name in stored if name.startswith(".")], [])

    def test_a_link_is_stored_as_a_link(self):
        self.install()
        for rel, target in (("codex/AGENTS.md", self.gantry / "AGENTS.md"),
                            ("claude/git-hooks", self.gantry / "git-hooks")):
            with self.subTest(rel=rel):
                self.assertTrue(self.history("ls-files", "-s", rel).startswith("120000 "))
                self.assertEqual(self.history("show", f"HEAD:{rel}"), str(target))
        self.assertNotIn("claude/git-hooks/", self.history("ls-files"))

    def test_codex_hooks_keep_every_other_handler(self):
        other = {"type": "command", "command": "racecar-hook.py"}
        start = {"matcher": "startup", "hooks": [{"type": "command", "command": "s.py"}]}
        self.codex.mkdir()
        (self.codex / "hooks.json").write_text(json.dumps({"hooks": {
            "PreToolUse": [{"matcher": "Bash", "hooks": [other]}], "SessionStart": [start]}}))
        self.install()
        hooks = json.loads((self.codex / "hooks.json").read_text())["hooks"]
        self.assertEqual(hooks["SessionStart"], [start])
        self.assertEqual(len(hooks["PreToolUse"]), 1)
        commands = [h["command"] for h in hooks["PreToolUse"][0]["hooks"]]
        self.assertEqual(commands, ["racecar-hook.py", GUARD])
        self.assertIn("already match", self.install().stdout)

    def test_codex_config_keeps_the_owners_tables(self):
        self.codex.mkdir()
        (self.codex / "config.toml").write_text('[projects."/x"]\ntrust_level = "trusted"\n')
        self.install()
        config = tomllib.loads((self.codex / "config.toml").read_text())
        self.assertEqual(config["projects"], {"/x": {"trust_level": "trusted"}})
        self.assertEqual(config["sandbox_mode"], "workspace-write")
        self.assertEqual(config["approval_policy"], "on-request")
        self.assertIn("already match", self.install().stdout)

    def test_codex_config_setting_gantrys_keys_is_refused(self):
        for line in ('sandbox_mode = "read-only"\n', "[shell_environment_policy]\ninherit = 'all'\n"):
            with self.subTest(line=line):
                self.codex.mkdir(exist_ok=True)
                (self.codex / "config.toml").write_text(line)
                result = self.run_install("--agent", "alice")
                self.assertEqual(result.returncode, 1)
                self.assertIn("refused", result.stderr)
                self.assertFalse(self.claude.exists(), "nothing is written when one target refuses")

    def test_pi_gets_the_guard_extension(self):
        self.install()
        link = self.pi / "extensions" / "gantry-guard.ts"
        self.assertEqual(os.readlink(link), str(self.gantry / "pi" / "gantry-guard.ts"))
        self.assertEqual(link.read_bytes(), (ROOT / "pi" / "gantry-guard.ts").read_bytes())

    def fake_install(self, name, code=0):
        """An install script in its own repo dir that logs its cwd and args, then exits `code`."""
        repo = self.home / "repos" / name
        repo.mkdir(parents=True)
        script = repo / "install"
        script.write_text(f'#!/bin/sh\necho "{name} $(pwd -P) $*" >> "$HOME/ran.log"\nexit {code}\n')
        script.chmod(0o755)
        return script

    def ran(self):
        log = self.home / "ran.log"
        return log.read_text().splitlines() if log.exists() else []

    def test_listed_installs_run_in_order_from_their_own_dir(self):
        first, second = self.fake_install("racecar"), self.fake_install("delphi")
        self.gantry.mkdir()
        (self.gantry / "installs").write_text(
            f"# after gantry\n{first}\n\n~/repos/delphi/install\n")
        self.install()
        self.assertTrue(self.settings.exists(), "gantry's own install ran first")
        self.assertEqual(self.ran(), [f"racecar {first.parent.resolve()} ",
                                      f"delphi {second.parent.resolve()} "])
        self.install()
        self.assertEqual(len(self.ran()), 4, "they run again when gantry already matches")

    def test_each_listed_install_is_announced_before_its_own_output(self):
        repo = self.home / "repos" / "racecar"
        repo.mkdir(parents=True)
        script = repo / "install"
        script.write_text('#!/bin/sh\necho "racecar install output"\n')
        script.chmod(0o755)
        self.gantry.mkdir()
        (self.gantry / "installs").write_text(f"{script}\n")
        out = self.install().stdout
        self.assertLess(out.index(f"install: running {script}"), out.index("racecar install output"))

    def test_the_first_failing_install_stops_the_rest(self):
        bad, after = self.fake_install("bad", code=3), self.fake_install("after")
        self.gantry.mkdir()
        (self.gantry / "installs").write_text(f"{bad}\n{after}\n")
        result = self.run_install("--agent", "alice")
        self.assertEqual(result.returncode, 3)
        self.assertIn(f"{bad} exited 3", result.stderr)
        self.assertEqual([line.split()[0] for line in self.ran()], ["bad"])

    def test_a_missing_listed_install_fails(self):
        self.gantry.mkdir()
        (self.gantry / "installs").write_text(f"{self.home / 'nowhere' / 'install'}\n")
        result = self.run_install("--agent", "alice")
        self.assertEqual(result.returncode, 1)
        self.assertIn("could not run", result.stderr)

    def test_a_dry_run_passes_dry_run_to_listed_installs(self):
        script = self.fake_install("racecar")
        self.gantry.mkdir()
        (self.gantry / "installs").write_text(f"{script}\n")
        self.install("--dry-run")
        self.assertEqual(self.ran(), [f"racecar {script.parent.resolve()} --dry-run"])
        self.assertFalse(self.claude.exists())

    def test_without_a_list_install_says_where_it_goes(self):
        self.assertIn(str(self.gantry / "installs"), self.install().stdout)

    def test_a_pycache_directory_is_not_installed(self):
        repo = self.home / "repo"
        shutil.copytree(ROOT, repo, ignore=shutil.ignore_patterns(".git", "__pycache__"))
        cache = repo / "shared" / "skills" / "qux-mail" / "__pycache__"
        cache.mkdir()
        (cache / "mail.cpython.pyc").write_text("")
        result = self.run_install("--agent", "alice", "--dry-run", root=repo)
        self.assertNotIn("__pycache__", result.stdout)
        self.run_install("--agent", "alice", root=repo)
        self.assertEqual(list(self.home.joinpath(".agents").rglob("__pycache__")), [])


class AutoModePolicy(unittest.TestCase):
    """The auto-mode policy text states the same commit and push rules as shared/AGENTS.md."""

    def setUp(self):
        settings = json.loads((ROOT / "claude" / "settings.json").read_text())
        self.policy = "\n".join(settings["autoMode"]["environment"])

    def test_a_commit_runs_and_every_push_is_the_owners(self):
        self.assertIn("A commit runs; an amend asks.", self.policy)
        self.assertIn("the agent never pushes", self.policy)

    def test_no_push_is_named_as_an_action_that_asks(self):
        self.assertNotIn("pushing a feature branch", self.policy)
        self.assertNotIn("approves every commit", self.policy)
        self.assertNotIn("before pushing", self.policy)


if __name__ == "__main__":
    unittest.main()
