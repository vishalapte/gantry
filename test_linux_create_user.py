"""Tests for shared/skills/linux-create-user. Run: python3 -m unittest test_linux_create_user

Lives at the repo root for the reason test_git_boundary.py gives: a top-level file is never
installed. Every test runs against FakeHost, which replaces the script's one ssh
function. It runs the read-only probe under bash with FAKE_SHELL in front: getent and sudo
answer from FakeHost's passwd and group tables, and every test, sed or grep of an absolute path
goes to FAKE_FS, which answers from its file and symlink tables as the identity the command
runs as, root or the account after `sudo -u`. It carries out the commands of the apply script
itself. `bash -n` checks every script the run sends. Nothing touches the network or a real host.
"""

import contextlib
import importlib.util
import io
import json
import os
import re
import shlex
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path
from unittest import mock

SCRIPT = Path(__file__).resolve().parent / "shared" / "skills" / "linux-create-user" / "create_user.py"
spec = importlib.util.spec_from_file_location("create_user", SCRIPT)
cu = importlib.util.module_from_spec(spec)
spec.loader.exec_module(cu)

HOST = "host.example.com"
KEYS = ["ssh-ed25519 AAAAC3NzaOne alice@laptop", "ssh-rsa AAAAB3NzaTwo alice@desk"]
SHADOW = "root:$6$NOTAHASH:20000:0:99999:7:::\n"  # a root-only file's contents

# Put in front of the probe. getent and sudo -l answer from FakeHost's tables; a test, sed or
# grep of an absolute path goes to FAKE_FS as the identity it runs as, root or the account after
# sudo -u. A command the fake does not model fails the probe rather than reaching this machine's
# own files; `[[` and `<` cannot be overridden, so FakeHost.probe refuses a script that uses them.
FAKE_SHELL = r"""
fake() { "$FAKE_PY" -I -S -c "$FAKE_FS" "$FAKE_STATE" "${AS:-root}" "$@"; local s=$?; [ "$s" != 98 ] || exit 98; return "$s"; }
getent() {
  local table="$FAKE_PASSWD"; [ "$1" = passwd ] || table="$FAKE_GROUP"
  if [ $# = 1 ]; then printf '%s\n' "$table"; else printf '%s\n' "$table" | command grep "^$2:" || return 2; fi
}
hostname() { echo host; }
sudo() {
  case "$1" in
    -l) while IFS= read -r line; do case "$line" in "$3|"*) echo "${line#*|}" ;; esac; done <<< "$FAKE_SUDO_L" ;;
    -u) local AS="$2"; shift 2; "$@" ;;
    *) echo "fake host: sudo $*" >&2; exit 98 ;;
  esac
}
test() { case "$#:$1:$2" in 2:-[a-hkprsuwxGLNOS]:/*) fake test "$@" ;; *) builtin test "$@" ;; esac; }
[() { local n=$#; [[ "${!n}" == "]" ]] || return 2; test "${@:1:$((n-1))}"; }
sed() { case "${!#}" in /*) fake sed "$@" ;; *) command sed "$@" ;; esac; }
grep() { case "${!#}" in /*) fake grep "$@" ;; *) command grep "$@" ;; esac; }
for c in cat head tail stat ls find readlink cp mv awk dd od wc; do
  eval "$c() { echo 'fake host does not model $c' >&2; exit 98; }"
done
"""

# FakeHost's files, for one test, sed or grep the probe makes (FAKE_SHELL's fake). `links` maps a
# path to the absolute path it points at, as a symlink does. Root may stat and read anything. An
# account may stat a path in no home (/etc) or in its own home, and read only inside its own:
# homes are closed to other accounts, and /etc/shadow is root's. Exit 98: the fake cannot model it.
FAKE_FS = r"""
import json, re, sys
state, who, command, *args = sys.argv[1:]
data = json.load(open(state))
files, links, homes = data["files"], data["links"], data["homes"]


def cannot(what):
    print(f"fake host cannot model {what}", file=sys.stderr)
    sys.exit(98)


def resolve(path):
    for _ in range(40):
        link = next((l for l in links if path == l or path.startswith(l + "/")), None)
        if link is None:
            return path
        path = links[link] + path[len(link):]
    cannot(f"a symlink loop at {path}")


def may(path, read):
    if who == "root":
        return True
    owner = next((user for user, home in homes.items() if path == home or path.startswith(home + "/")), None)
    return owner == who if read else owner in (None, who)


path = args[-1]
real = resolve(path)
with open(data["log"], "a") as log:
    log.write(f"{who} {command} {path}\n")
if command == "test":
    if args[0] not in ("-f", "-e", "-s"):
        cannot(f"test {args[0]}")
    found = may(real, read=False) and real in files
    sys.exit(0 if found and (args[0] != "-s" or files[real]) else 1)
if command == "sed" and not (len(args) == 2 and re.fullmatch(r"s/\^/.*/", args[0])):
    cannot(f"sed {args}")
if command == "grep" and not (len(args) == 3 and args[0] == "-qxF"):
    cannot(f"grep {args}")
if not may(real, read=False) or (real in files and not may(real, read=True)):
    print(f"{command}: {path}: Permission denied", file=sys.stderr)
    sys.exit(2)
if real not in files:
    print(f"{command}: {path}: No such file or directory", file=sys.stderr)
    sys.exit(2)
lines = files[real].splitlines()
if command == "sed":
    prefix = args[0][len("s/^/"):-1]
    sys.stdout.write("".join(prefix + line + "\n" for line in lines))
    sys.exit(0)
sys.exit(0 if args[1] in lines else 1)
"""


class FakeHost:
    """A host with root, ubuntu and the sudo group, enough for the probe and the apply script.

    `links` maps a path to the absolute path it points at, as a symlink would. Root may stat and
    read anything. An account may stat a path that lies in no home (/etc) or in its own home, and
    read only inside its own home: homes are not open to other accounts, /etc/shadow is root's."""

    def __init__(self):
        self.passwd = {"root": [0, 0, "/root", "/bin/bash"], "ubuntu": [1000, 1000, "/home/ubuntu", "/bin/bash"]}
        self.groups = {"root": [0, []], "sudo": [27, ["ubuntu"]], "ubuntu": [1000, []]}
        self.files = {}
        self.links = {}
        self.probes = 0
        self.replies = []  # the probe's stdout, as the host sent it back
        self.accesses = []  # (identity, command, path) for each file the probe tested or read
        self.applied = []
        self.aliases = []
        self.logins = []
        self.writers = []  # (account, path) for each append the apply script makes

    def ssh(self, host, user, script, alias=None):
        assert host == HOST
        self.aliases.append(alias)
        self.logins.append(user)
        check = subprocess.run(["bash", "-n"], input=script, capture_output=True, text=True)
        assert check.returncode == 0, f"bash -n: {check.stderr}\n{script}"
        if 'echo "hostname=' in script:
            self.probes += 1
            return self.probe(host, script)
        self.applied.append(script)
        self.apply(script)
        return ""

    def probe(self, host, script):
        """Run the probe under bash as the real ssh() would see it: stdout back, or a refusal."""
        assert "[[" not in script and not re.search(r"<\s*\"?[$/]", script), "the fake cannot model this read"
        with tempfile.TemporaryDirectory() as tmp:
            state, log = Path(tmp) / "state.json", Path(tmp) / "accesses"
            homes = {user: home for user, (_, _, home, _) in self.passwd.items()}
            state.write_text(json.dumps({"files": self.files, "links": self.links, "homes": homes, "log": str(log)}))
            env = dict(os.environ, FAKE_PY=sys.executable, FAKE_FS=FAKE_FS, FAKE_STATE=str(state),
                       FAKE_PASSWD="\n".join(f"{user}:x:{u}:{g}::{home}:{shell}"
                                             for user, (u, g, home, shell) in self.passwd.items()),
                       FAKE_GROUP="\n".join(f"{group}:x:{gid}:{','.join(members)}"
                                            for group, (gid, members) in self.groups.items()),
                       FAKE_SUDO_L="\n".join(f"{user}|{line}" for user in self.passwd for line in self.sudo_l(user)))
            done = subprocess.run(["bash", "-s"], input=FAKE_SHELL + script, capture_output=True, text=True, env=env)
            if log.exists():
                self.accesses += [tuple(line.split(" ", 2)) for line in log.read_text().splitlines()]
        self.replies.append(done.stdout)
        if done.returncode != 0:  # as cu.ssh() reports a remote failure
            raise cu.Refusal(f"on {host}, exit {done.returncode}: {(done.stderr or done.stdout).strip()}")
        return done.stdout

    def sudo_l(self, name):
        """What `sudo -l -U name` lists for the sudoers lines naming `name`, from every file:
        `name ALL=(postgres) NOPASSWD:ALL` is listed as `    (postgres) NOPASSWD: ALL`, and a
        line with no run-as list as `(root)`. The probe's grep is then applied to these lines."""
        listed = []
        for path, text in self.files.items():
            if path.startswith("/etc/sudoers"):
                for line in text.splitlines():
                    m = re.match(rf"{re.escape(name)} +\S+ *= *(\([^)]*\))? *(.*)$", line)
                    if m:
                        listed.append(f"    {m.group(1) or '(root)'} {re.sub(r'NOPASSWD: *', 'NOPASSWD: ', m.group(2))}")
        return listed

    def lines(self, path):
        return self.files[path].splitlines() if path in self.files else []

    def apply(self, script):
        home, tmp = None, []
        for line in script.splitlines():
            words = shlex.split(line) if not line.startswith("if ") else []
            if home:
                words = [w.replace("$home", home) for w in words]
            if words[:1] == ["useradd"] and "--user-group" in words:
                uid, name = int(words[words.index("--uid") + 1]), words[-1]
                self.passwd[name] = [uid, uid, f"/home/{name}", "/bin/bash"]
                self.groups[name] = [uid, []]
            elif words[:2] == ["groupadd", "-r"]:
                self.groups[words[-1]] = [int(words[3]), []]
            elif words[:2] == ["useradd", "-r"]:
                opts = {flag: words[words.index(flag) + 1] for flag in ("-u", "-g", "-d", "-s")}
                self.passwd[words[-1]] = [int(opts["-u"]), int(opts["-g"]), opts["-d"], opts["-s"]]
            elif words[:3] == ["usermod", "-aG", "sudo"]:
                self.groups["sudo"][1].append(words[3])
            elif line.startswith("home=$(getent passwd"):
                home = self.passwd[shlex.split(line.split("passwd ", 1)[1].split(" |")[0])[0]][2]
            elif words[:2] == ["printf", "%s\\n"] and words[-2] == ">":
                tmp = words[2:-2]
            elif words[:2] == ["printf", "%s\\n"] and "|" in words:
                bar = words.index("|")
                user, rest = words[bar + 3], words[bar + 4:]
                assert words[bar + 1:bar + 3] == ["sudo", "-u"] and rest[:2] == ["tee", "-a"], line
                self.writers.append((user, rest[2]))
                self.files[rest[2]] = self.files.get(rest[2], "") + "".join(w + "\n" for w in words[2:bar])
            elif words[:1] == ["install"] and "$tmp" in words:
                assert "visudo -cqf \"$tmp\"" in script.split(line)[0], "visudo must check before install"
                self.files[words[-1]] = "".join(w + "\n" for w in tmp)
            elif "ssh-keygen" in words:
                path, comment = words[words.index("-f") + 1], words[words.index("-C") + 1]
                self.files[path] = "PRIVATE\n"
                self.files[path + ".pub"] = f"ssh-ed25519 AAAAC3NzaDeploy {comment}\n"


class Case(unittest.TestCase):
    def setUp(self):
        self.host = FakeHost()
        patches = [mock.patch.object(cu, "ssh", self.host.ssh),
                   mock.patch.object(cu, "known_as", lambda host, conf=None: None),
                   mock.patch.object(cu, "ssh_config", lambda host: {"user": "admin", "hostname": host}),
                   mock.patch.object(cu, "github_keys", lambda gid: list(KEYS))]
        for patch in patches:
            patch.start()
            self.addCleanup(patch.stop)

    def run_script(self, *argv):
        out = io.StringIO()
        saved, sys.argv = sys.argv, ["create_user.py", *argv]
        try:
            with contextlib.redirect_stdout(out), contextlib.redirect_stderr(out):
                with self.assertRaises(SystemExit) as exit_:
                    cu.main()
        finally:
            sys.argv = saved
        return exit_.exception.code, out.getvalue()

    def apply_as_shown(self, *argv):
        """The skill's flow: a dry run, then the command its last line names (--uid N --apply)."""
        _, dry = self.run_script(*argv)
        again = re.search(r"Run again with (--uid (\d+) )?--apply", dry)
        self.assertTrue(again, dry)
        uid = ["--uid", again.group(2)] if again.group(2) else []
        code, out = self.run_script(*[a for a in argv if not (uid and a == "--service")], *uid, "--apply")
        return code, dry + out


class Person(Case):
    ARGS = (HOST, "alice", "--uid", "1001", "--github", "alice", "--sudo")

    def test_dry_run_reads_the_host_and_writes_nothing(self):
        code, out = self.run_script(*self.ARGS)
        self.assertEqual(code, 1, out)
        for row in ("CREATE   account", "ADD      sudo group", "CREATE   sudoers", "ADD      authorized_keys"):
            self.assertIn(row, out)
        self.assertIn("Dry run: nothing written", out)
        self.assertEqual(self.host.applied, [])

    def test_apply_makes_the_person_as_the_history_did(self):
        code, out = self.run_script(*self.ARGS, "--apply")
        self.assertEqual(code, 0, out)
        self.assertIn("After apply: 0 rows not ok", out)
        self.assertEqual(self.host.passwd["alice"], [1001, 1001, "/home/alice", "/bin/bash"])
        self.assertEqual(self.host.groups["alice"][0], 1001)
        self.assertIn("alice", self.host.groups["sudo"][1])
        self.assertEqual(self.host.files["/etc/sudoers.d/90-alice"], "alice ALL=(ALL) NOPASSWD:ALL\n")
        self.assertEqual(self.host.lines("/home/alice/.ssh/authorized_keys"), KEYS)
        script = self.host.applied[0]
        self.assertIn("useradd --uid 1001 --user-group --create-home --shell /bin/bash alice", script)
        self.assertIn("chmod 600", script)

    def test_a_second_apply_writes_nothing(self):
        self.run_script(*self.ARGS, "--apply")
        code, out = self.run_script(*self.ARGS, "--apply")
        self.assertEqual(code, 0, out)
        self.assertEqual(len(self.host.applied), 1)

    def test_keys_are_added_never_removed(self):
        self.run_script(HOST, "alice", "--uid", "1001", "--apply")
        self.host.files["/home/alice/.ssh/authorized_keys"] = "ssh-ed25519 AAAAC3NzaOther other\n" + KEYS[0] + "\n"
        code, out = self.run_script(HOST, "alice", "--uid", "1001", "--github", "alice", "--apply")
        self.assertEqual(code, 0, out)
        self.assertIn("1 of 2 keys", out)
        keys = self.host.lines("/home/alice/.ssh/authorized_keys")
        self.assertEqual(keys, ["ssh-ed25519 AAAAC3NzaOther other", KEYS[0], KEYS[1]])

    def test_a_key_with_options_counts_as_present(self):
        self.run_script(HOST, "alice", "--uid", "1001", "--apply")
        self.host.files["/home/alice/.ssh/authorized_keys"] = "".join(f'from="10.0.0.1" {k}\n' for k in KEYS)
        code, out = self.run_script(HOST, "alice", "--uid", "1001", "--github", "alice")
        self.assertEqual(code, 0, out)
        self.assertIn("all 2 keys", out)

    def test_another_sudoers_line_is_edited_and_named(self):
        self.run_script(*self.ARGS, "--apply")
        self.host.files["/etc/sudoers.d/90-alice"] = "alice ALL=(ALL) ALL\n"
        code, out = self.run_script(*self.ARGS)
        self.assertIn("EDIT     sudoers", out)
        self.assertIn("was: alice ALL=(ALL) ALL", out)

    def test_nopasswd_granted_in_another_file_is_ok(self):
        self.run_script(HOST, "alice", "--uid", "1001", "--apply")
        self.host.groups["sudo"][1].append("alice")
        self.host.files["/etc/sudoers.d/90-cloud-init-users"] = "ubuntu ALL=(ALL) NOPASSWD:ALL\nalice ALL=(ALL) NOPASSWD: ALL\n"
        code, out = self.run_script(HOST, "alice", "--uid", "1001", "--sudo", "--apply")
        self.assertEqual(code, 0, out)
        self.assertIn("ok       sudoers          NOPASSWD: ALL already granted elsewhere", out)
        self.assertNotIn("/etc/sudoers.d/90-alice", self.host.files)

    def test_nopasswd_to_another_account_is_not_a_grant(self):
        self.run_script(HOST, "alice", "--uid", "1001", "--apply")
        self.host.groups["sudo"][1].append("alice")
        self.host.files["/etc/sudoers.d/90-cloud-init-users"] = "alice ALL=(postgres) NOPASSWD: ALL\n"
        code, out = self.run_script(HOST, "alice", "--uid", "1001", "--sudo")
        self.assertEqual(code, 1, out)
        self.assertIn("CREATE   sudoers          /etc/sudoers.d/90-alice", out)
        self.assertNotIn("already granted", out)

    def test_a_host_without_a_sudo_group_is_a_conflict(self):
        del self.host.groups["sudo"]
        code, out = self.run_script(*self.ARGS, "--apply")
        self.assertEqual(code, 1)
        self.assertIn("CONFLICT sudo group", out)
        self.assertEqual(self.host.applied, [])


class HomeWrites(Case):
    """Root never writes inside the account's home: a symlink the account planted there would
    point root's write, or chown, at a file the account could not touch itself."""

    def test_every_write_under_the_home_runs_as_the_account(self):
        for name, args, wrote in (("alice", ["--github", "alice"], "authorized_keys"),
                                  ("svc", ["--deploy-key", "app"], "config")):
            with self.subTest(name=name):
                code, out = self.apply_as_shown(HOST, name, *args)
                self.assertEqual(code, 0, out)
                script = self.host.applied[-1]
                self.assertNotIn("chown", script)
                # Every command that names a path in the home, a test such as [ -s included,
                # starts with sudo -u: the command begins after the last ;, |, &&, $(, if, then or [.
                for line in script.splitlines():
                    for path in re.finditer(r'"\$home', line):
                        command = re.split(r"\$\(|;|\||&&|\bif\b|\bthen\b|\[ ", line[:path.start()])[-1]
                        self.assertTrue(command.lstrip().startswith(f"sudo -u {name} "), line)
                self.assertIn((name, wrote), [(u, p.rsplit("/", 1)[1]) for u, p in self.host.writers])
        self.assertEqual({user for user, _ in self.host.writers}, {"alice", "svc"})


class HomeReads(Case):
    """Root never tests or reads inside the account's home either: a symlink the account planted
    there would have root print, or answer a question about, a file the account cannot read."""

    def setUp(self):
        super().setUp()
        self.host.files["/etc/shadow"] = SHADOW
        self.host.files["/root/.ssh/authorized_keys"] = "".join(k + "\n" for k in KEYS)

    def assertNothingLeaked(self, out):
        for secret in ("NOTAHASH", *KEYS):
            self.assertFalse(any(secret in reply for reply in self.host.replies), secret)
        self.assertNotIn("NOTAHASH", out)

    def test_a_normal_home_is_tested_and_read_as_the_account(self):
        self.run_script(HOST, "svc", "--uid", "703", "--deploy-key", "app", "--apply")
        code, out = self.run_script(HOST, "svc", "--uid", "703", "--deploy-key", "app")
        self.assertEqual(code, 0, out)
        in_home = [(who, command, path) for who, command, path in self.host.accesses if path.startswith("/var/lib/svc/")]
        self.assertEqual({path.rsplit("/", 1)[1] for _, _, path in in_home},
                         {"authorized_keys", "id_ed25519_app", "id_ed25519_app.pub", "config"})
        self.assertEqual({who for who, _, _ in in_home}, {"svc"})

    def test_a_symlinked_authorized_keys_is_read_as_the_account_and_refused(self):
        self.run_script(HOST, "alice", "--uid", "1001", "--apply")
        self.host.links["/home/alice/.ssh/authorized_keys"] = "/etc/shadow"
        code, out = self.run_script(HOST, "alice", "--uid", "1001", "--github", "alice")
        self.assertEqual(code, 2, out)
        self.assertIn("alice cannot read /home/alice/.ssh/authorized_keys in its own home", out)
        self.assertNothingLeaked(out)

    def test_a_symlinked_ssh_directory_is_not_read_by_root(self):
        self.run_script(HOST, "alice", "--uid", "1001", "--apply")
        self.host.links["/home/alice/.ssh"] = "/root/.ssh"
        code, out = self.run_script(HOST, "alice", "--uid", "1001", "--github", "alice")
        self.assertEqual(code, 1, out)
        self.assertIn("ADD      authorized_keys  2 of 2 keys", out)  # root's keys are not alice's
        self.assertNothingLeaked(out)

    def test_a_symlinked_deploy_key_or_config_is_read_as_the_account_and_refused(self):
        for link, path in (("id_ed25519_app.pub", "/etc/shadow"), ("config", "/etc/app-config")):
            with self.subTest(link=link):
                self.setUp()
                self.run_script(HOST, "svc", "--uid", "703", "--apply")
                self.host.files["/etc/app-config"] = "Host app.github.com\n"
                self.host.links[f"/var/lib/svc/.ssh/{link}"] = path
                code, out = self.run_script(HOST, "svc", "--uid", "703", "--deploy-key", "app")
                self.assertEqual(code, 2, out)
                self.assertIn(f"svc cannot read /var/lib/svc/.ssh/{link} in its own home", out)
                self.assertNotIn("ok       ssh alias", out)
                self.assertNothingLeaked(out)


class Service(Case):
    def test_apply_makes_the_service_account_as_the_history_did(self):
        code, out = self.run_script(HOST, "svc", "--uid", "703", "--apply")
        self.assertEqual(code, 0, out)
        self.assertEqual(self.host.passwd["svc"], [703, 703, "/var/lib/svc", "/usr/sbin/nologin"])
        self.assertEqual(self.host.groups["svc"][0], 703)
        script = self.host.applied[0]
        self.assertIn("groupadd -r -g 703 svc", script)
        self.assertIn("useradd -r -u 703 -g 703 -m -d /var/lib/svc -s /usr/sbin/nologin svc", script)

    def test_deploy_key_and_alias(self):
        code, out = self.run_script(HOST, "svc", "--uid", "703", "--deploy-key", "app", "--apply")
        self.assertEqual(code, 0, out)
        config = self.host.lines("/var/lib/svc/.ssh/config")
        self.assertEqual(config, ["Host app.github.com", "    HostName github.com", "    User git",
                                  "    IdentityFile /var/lib/svc/.ssh/id_ed25519_app", "    IdentitiesOnly yes"])
        self.assertIn("ssh-ed25519 AAAAC3NzaDeploy app@host", out)
        self.assertIn("git clone git@app.github.com:<org>/<repo>.git", out)
        code, out = self.run_script(HOST, "svc", "--uid", "703", "--deploy-key", "app", "--apply")
        self.assertEqual(code, 0, out)
        self.assertEqual(len(self.host.applied), 1)

    def test_a_private_key_without_its_public_half_is_a_conflict(self):
        self.run_script(HOST, "svc", "--uid", "703", "--apply")
        self.host.files["/var/lib/svc/.ssh/id_ed25519_app"] = "PRIVATE\n"
        code, out = self.run_script(HOST, "svc", "--uid", "703", "--deploy-key", "app", "--apply")
        self.assertEqual(code, 1)
        self.assertIn("exists without its .pub", out)
        self.assertEqual(len(self.host.applied), 1)

    def test_a_public_key_without_its_private_half_is_a_conflict(self):
        self.run_script(HOST, "svc", "--uid", "703", "--apply")
        self.host.files["/var/lib/svc/.ssh/id_ed25519_app.pub"] = "ssh-ed25519 AAAAC3NzaHalf app@host\n"
        code, out = self.run_script(HOST, "svc", "--uid", "703", "--deploy-key", "app", "--apply")
        self.assertEqual(code, 1, out)
        self.assertIn("CONFLICT deploy key", out)
        self.assertIn("id_ed25519_app.pub exists without its private key", out)
        self.assertNotIn("add this as a read-only deploy key", out)
        self.assertEqual(len(self.host.applied), 1)


class SudoGrant(unittest.TestCase):
    """The probe's own `sudo -l -U` check, run by bash with getent, hostname and sudo stubbed:
    only a NOPASSWD grant of ALL to root counts as already granted."""

    STUBS = "\n".join([
        'getent() { if [ "$1" = passwd ]; then echo "alice:x:1001:1001::/nonexistent:/bin/bash"; fi; }',
        "hostname() { echo host; }",
        'sudo() { printf "%s\\n" "User alice may run the following commands on host:" "$LISTED"; }',
    ])

    def granted(self, listed):
        done = subprocess.run(["bash", "-c", self.STUBS + "\n" + cu.probe_script("alice", None)],
                              env={"PATH": "/usr/bin:/bin", "LISTED": listed}, capture_output=True, text=True)
        self.assertEqual(done.returncode, 0, done.stderr)
        return "sudo_nopasswd=yes" in done.stdout.splitlines()

    def test_only_nopasswd_all_as_root_counts(self):
        for listed, want in (("    (ALL) NOPASSWD: ALL", True), ("    (ALL : ALL) NOPASSWD: ALL", True),
                             ("    (ALL:ALL) NOPASSWD: ALL", True), ("    (root) NOPASSWD: ALL", True),
                             ("    (postgres) NOPASSWD: ALL", False), ("    (ALL, !root) NOPASSWD: ALL", False),
                             ("    (ALL : ALL) ALL", False), ("    (ALL) NOPASSWD: /usr/bin/systemctl", False)):
            with self.subTest(listed=listed):
                self.assertEqual(self.granted(listed), want)


class Defaults(Case):
    def test_no_uid_picks_the_next_person_uid_and_says_so(self):
        self.host.passwd["bob"] = [1001, 1001, "/home/bob", "/bin/bash"]
        self.host.groups["bob"] = [1001, []]
        code, out = self.run_script(HOST, "alice", "--github", "alice")
        self.assertEqual(code, 1, out)
        self.assertIn("uid         1002     next free in 1000..59999; highest in use 1001", out)
        self.assertIn("kind        person   no --service or --deploy-key", out)
        self.assertIn("sudo        no       no --sudo", out)
        self.assertNotIn("ssh keys", out)  # given, so not a default
        self.assertIn("CREATE   account          alice uid=1002 gid=1002", out)

    def test_a_uid_whose_gid_is_taken_is_skipped(self):
        self.host.groups["docker"] = [1001, []]
        code, out = self.apply_as_shown(HOST, "alice")
        self.assertEqual(code, 0, out)
        self.assertEqual(self.host.passwd["alice"][0], 1002)

    def test_apply_keeps_the_uid_the_dry_run_showed(self):
        code, out = self.run_script(HOST, "alice")
        self.assertIn("Run again with --uid 1001 --apply", out)
        self.host.passwd["bob"] = [1001, 1001, "/home/bob", "/bin/bash"]  # takes it before the apply
        self.host.groups["bob"] = [1001, []]
        code, out = self.run_script(HOST, "alice", "--apply")
        self.assertEqual(code, 2, out)
        self.assertIn("--apply on a new account needs --uid", out)
        self.assertIn("the next free uid now is 1002", out)
        code, out = self.run_script(HOST, "alice", "--uid", "1001", "--apply")
        self.assertEqual(code, 1, out)
        self.assertIn("uid 1001 belongs to bob", out)
        self.assertNotIn("alice", self.host.passwd)
        self.assertEqual(self.host.applied, [])

    def test_a_person_without_github_is_told_no_key_can_log_in(self):
        code, out = self.run_script(HOST, "alice")
        self.assertIn("ssh keys    none     no --github, so no SSH key can log in as this user", out)

    def test_service_without_uid_starts_at_700_then_follows_the_highest(self):
        code, out = self.apply_as_shown(HOST, "deploy", "--service")
        self.assertEqual(code, 0, out)
        self.assertEqual(self.host.passwd["deploy"][0], 700)
        self.assertIn("first in 700..999; none in use", out)
        self.assertIn("deploy key  none", out)
        code, out = self.apply_as_shown(HOST, "worker", "--deploy-key", "app")
        self.assertEqual(code, 0, out)
        self.assertEqual(self.host.passwd["worker"][0], 701)
        self.assertNotIn("kind ", out)  # --deploy-key made it a service; nothing defaulted

    def test_a_service_uid_skips_the_systems_accounts_counting_down_from_999(self):
        # As Ubuntu leaves them: user and group ids interleave, and together they run to 999.
        for name, uid in (("sshd", 997), ("messagebus", 998)):
            self.host.passwd[name] = [uid, uid, "/nonexistent", "/usr/sbin/nologin"]
            self.host.groups[name] = [uid, []]
        self.host.groups["systemd-journal"] = [999, []]
        code, out = self.apply_as_shown(HOST, "deploy", "--service")
        self.assertEqual(code, 0, out)
        self.assertEqual(self.host.passwd["deploy"][0], 700)
        self.assertIn("first in 700..999; none in use; 997..999 are the system's", out)
        code, out = self.apply_as_shown(HOST, "worker", "--service")
        self.assertEqual(code, 0, out)
        self.assertEqual(self.host.passwd["worker"][0], 701)
        self.assertIn("next free in 700..999; highest in use 700; 997..999 are the system's", out)

    def test_an_existing_account_without_a_uid_keeps_its_own(self):
        self.run_script(HOST, "alice", "--uid", "1005", "--apply")
        code, out = self.run_script(HOST, "alice")
        self.assertEqual(code, 0, out)
        self.assertIn("uid         1005     alice already exists at it", out)
        self.assertEqual(len(self.host.applied), 1)

    def test_an_existing_service_named_without_a_uid_is_checked_as_a_service(self):
        self.run_script(HOST, "svc", "--uid", "703", "--apply")
        code, out = self.run_script(HOST, "svc", "--github", "x")
        self.assertEqual(code, 2)
        self.assertIn("uid 703 is a service account", out)

    def test_given_values_are_not_listed_as_defaults(self):
        code, out = self.run_script(f"admin@{HOST}", "alice", "--uid", "1003", "--github", "alice", "--sudo")
        self.assertNotIn("Defaults", out)


class Login(Case):
    def test_login_at_host_is_the_account_ssh_logs_in_as(self):
        code, out = self.run_script(f"ops@{HOST}", "alice")
        self.assertEqual(set(self.host.logins), {"ops"})
        self.assertIn(f"{HOST} as ops", out)
        self.assertNotIn("login ", out)  # given, so not a default

    def test_without_login_the_ssh_config_user_is_used_and_shown(self):
        code, out = self.run_script(HOST, "alice")
        self.assertEqual(set(self.host.logins), {"admin"})
        self.assertIn("login       admin    the User your ssh config sets for this host", out)

    def test_without_login_or_config_the_local_username_is_shown(self):
        me = cu.getpass.getuser()
        with mock.patch.object(cu, "ssh_config", lambda host: {"user": me}):
            code, out = self.run_script(HOST, "alice")
        self.assertIn("your local username; no User for this host in your ssh config", out)

    def test_a_bad_login_is_refused_before_ssh(self):
        code, out = self.run_script(f"Bad@{HOST}", "alice")
        self.assertEqual(code, 2)
        self.assertIn("is not a Linux user name to log in as", out)
        self.assertEqual(self.host.probes, 0)

    def test_uid_and_service_cannot_both_be_given(self):
        code, out = self.run_script(HOST, "svc", "--uid", "703", "--service")
        self.assertEqual(code, 2)
        self.assertIn("not allowed with argument", out)


class Conflicts(Case):
    def test_an_existing_name_at_another_uid_is_never_renumbered(self):
        code, out = self.run_script(HOST, "ubuntu", "--uid", "1005", "--apply")
        self.assertEqual(code, 1)
        self.assertIn("exists at uid 1000; an account is never renumbered", out)
        self.assertEqual(self.host.applied, [])

    def test_a_uid_that_belongs_to_another_account_is_a_conflict(self):
        code, out = self.run_script(HOST, "alice", "--uid", "1000", "--apply")
        self.assertEqual(code, 1)
        self.assertIn("uid 1000 belongs to ubuntu", out)

    def test_a_group_with_the_name_and_no_user_is_a_conflict(self):
        self.host.groups["alice"] = [2000, []]
        code, out = self.run_script(HOST, "alice", "--uid", "1001", "--apply")
        self.assertEqual(code, 1)
        self.assertIn("group alice exists at gid 2000", out)


class Refusals(Case):
    def test_a_bare_call_prints_the_help_and_reads_nothing(self):
        code, out = self.run_script()
        self.assertEqual(code, 2)
        self.assertEqual(out, cu.__doc__.strip() + "\n")
        self.assertEqual(self.host.probes, 0)

    def test_arguments_are_refused_before_ssh(self):
        cases = [(("alice", "--uid", "703", "--sudo"), "--sudo and --github are for a person"),
                 (("svc", "--uid", "1003", "--deploy-key", "app"), "--deploy-key is for a service account"),
                 (("Alice", "--uid", "1001"), "not a Linux user name"),
                 (("alice", "--uid", "0"), "outside 1..59999"),
                 (("svc", "--uid", "703", "--deploy-key", "a/b"), "letters, digits")]
        for argv, message in cases:
            code, out = self.run_script(HOST, *argv)
            self.assertEqual(code, 2, argv)
            self.assertIn(message, out)
        self.assertEqual(self.host.probes, 0)

    def test_a_github_account_with_no_keys_is_refused(self):
        response = mock.MagicMock()
        response.__enter__.return_value.read.return_value = b"\n"
        with mock.patch.object(cu.urllib.request, "urlopen", return_value=response):
            with self.assertRaises(cu.Refusal) as err:
                SCRIPT_GITHUB_KEYS("nobody")
        self.assertIn("lists no keys", str(err.exception))

    def test_ssh_and_sudo_failures_are_refusals(self):
        for code, stderr, message in ((255, "Connection timed out", "ssh host.example.com failed"),
                                      (1, "sudo: a password is required", "a password is required")):
            done = subprocess.CompletedProcess([], code, "", stderr)
            with mock.patch.object(cu.subprocess, "run", return_value=done):
                with self.assertRaises(cu.Refusal) as err:
                    SCRIPT_SSH(HOST, None, "true")
            self.assertIn(message, str(err.exception))


class HostKey(unittest.TestCase):
    """known_as(): ssh -G, ssh-keygen and ssh-keyscan are stubbed; known_hosts is a temp file."""

    KEY = ("ssh-ed25519", "AAAAC3NzaHost")

    def setUp(self):
        self.dir = Path(tempfile.mkdtemp())
        self.known = self.dir / "known_hosts"
        self.port, self.known_names, self.calls = "22", set(), []

    def local(self, argv, what, stdin=None):
        self.calls.append(argv)
        if argv[:2] == ["ssh", "-G"]:
            out = f"hostname {argv[2]}\nport {self.port}\nuserknownhostsfile {self.known} {self.dir / 'none'}\n"
            return subprocess.CompletedProcess(argv, 0, out, "")
        if argv[:2] == ["ssh-keygen", "-F"]:
            return subprocess.CompletedProcess(argv, 0 if argv[2] in self.known_names else 1, "", "")
        if argv[0] == "ssh-keyscan":
            return subprocess.CompletedProcess(argv, 0, f"{argv[-1]} {' '.join(self.KEY)}\n", "")
        if argv[:2] == ["ssh-keygen", "-lf"]:
            return subprocess.CompletedProcess(argv, 0, "256 SHA256:abc api.example.com (ED25519)\n", "")
        raise AssertionError(argv)

    def known_as(self, host):
        with mock.patch.object(cu, "local", self.local):
            return SCRIPT_KNOWN_AS(host)

    def test_a_name_ssh_knows_is_used_as_it_is(self):
        self.known.write_text("")
        self.known_names.add("api.example.com")
        self.assertIsNone(self.known_as("api.example.com"))
        self.assertFalse(any(c[0] == "ssh-keyscan" for c in self.calls))

    def test_an_unknown_name_with_a_known_key_uses_the_known_name(self):
        self.known.write_text("|1|hashed= ssh-rsa AAAAother\nmcp.example.com,52.0.0.1 " + " ".join(self.KEY) + "\n")
        self.assertEqual(self.known_as("api.example.com"), "mcp.example.com")

    def test_a_host_name_is_preferred_to_an_address(self):
        self.known.write_text("52.0.0.1 " + " ".join(self.KEY) + "\nmcp.example.com " + " ".join(self.KEY) + "\n")
        self.assertEqual(self.known_as("api.example.com"), "mcp.example.com")

    def test_a_key_known_only_under_a_hashed_name_is_refused(self):
        self.known.write_text("|1|hashed= " + " ".join(self.KEY) + "\n")
        with self.assertRaises(cu.Refusal) as err:
            self.known_as("api.example.com")
        self.assertIn("no name in known_hosts holds", str(err.exception))

    def test_an_unknown_key_is_refused_with_its_fingerprint(self):
        self.known.write_text("mcp.example.com ssh-ed25519 AAAAC3NzaOther\n")
        with self.assertRaises(cu.Refusal) as err:
            self.known_as("api.example.com")
        self.assertIn("SHA256:abc", str(err.exception))
        self.assertIn("ssh api.example.com true", str(err.exception))

    def test_a_port_is_part_of_the_lookup(self):
        self.known.write_text("")
        self.port = "2222"
        self.known_names.add("[api.example.com]:2222")
        self.assertIsNone(self.known_as("api.example.com"))

    def test_the_vouching_name_reaches_ssh_and_the_output(self):
        host = FakeHost()
        with mock.patch.object(cu, "ssh", host.ssh), mock.patch.object(cu, "known_as", lambda h, c=None: "mcp.example.com"), \
             mock.patch.object(cu, "ssh_config", lambda h: {"user": "admin"}):
            out = io.StringIO()
            saved, sys.argv = sys.argv, ["create_user.py", HOST, "svc", "--uid", "703"]
            try:
                with contextlib.redirect_stdout(out), self.assertRaises(SystemExit):
                    cu.main()
            finally:
                sys.argv = saved
        self.assertEqual(host.aliases, ["mcp.example.com"])
        self.assertIn("presents the key known as mcp.example.com", out.getvalue())


# The unpatched functions, for the tests that exercise them directly.
SCRIPT_GITHUB_KEYS = cu.github_keys
SCRIPT_SSH = cu.ssh
SCRIPT_KNOWN_AS = cu.known_as


if __name__ == "__main__":
    unittest.main()
