"""Tests for pi/gantry-guard.ts, the Pi extension. Run: python3 -m unittest test_pi_guard

The repo has no TypeScript toolchain, so each test runs the extension under the system `node`,
which strips the types itself from Node 22.18 on; without such a node the tests are skipped.
A driver imports the extension with HOME in a scratch directory, registers its tool_call
handler with a fake Pi, and sends one bash call (`ls`). The guard it consults is a stub that
always answers allow, so whatever blocks the call is the extension's own env.json check.
"""

import json
import os
import re
import shutil
import subprocess
import tempfile
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parent
EXTENSION = ROOT / "pi" / "gantry-guard.ts"
NODE = shutil.which("node")

DRIVER = """\
import { pathToFileURL } from "node:url";
process.env.HOME = process.argv[3];
const ext = await import(pathToFileURL(process.argv[2]).href);
let handler;
ext.default({ on: (name, fn) => { if (name === "tool_call") handler = fn; } });
const result = await handler({ toolName: "bash", input: { command: "ls" } }, { hasUI: false });
console.log(JSON.stringify({ result: result ?? null, hooksPath: process.env.GIT_CONFIG_KEY_0 ?? null }));
"""

STUB_GUARD = """\
#!/usr/bin/env python3
import json
import sys

sys.stdin.read()
print(json.dumps({"decision": "allow", "reason": "stub"}))
"""


def strips_types():
    """Whether the system node runs a .ts file without a toolchain (22.18+, 23.6+)."""
    if not NODE:
        return False
    out = subprocess.run([NODE, "--version"], capture_output=True, text=True, check=False)
    found = re.match(r"v(\d+)\.(\d+)", out.stdout.strip())
    if not found:
        return False
    major, minor = int(found[1]), int(found[2])
    return (major, minor) >= (23, 6) or (major == 22 and minor >= 18)


@unittest.skipUnless(strips_types(), "needs node 22.18 or later to run the .ts extension")
class EnvLoad(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.home = Path(tmp.name)
        hooks = self.home / ".gantry" / "hooks"
        hooks.mkdir(parents=True)
        (hooks / "guard.py").write_text(STUB_GUARD)
        (hooks / "guard.py").chmod(0o755)
        self.env_json = self.home / ".gantry" / "env.json"
        self.driver = self.home / "drive.mjs"
        self.driver.write_text(DRIVER)

    def call_ls(self):
        """The handler's answer to `ls`, and core.hooksPath as the extension left it."""
        env = {k: v for k, v in os.environ.items() if not k.startswith("GIT_CONFIG_")}
        out = subprocess.run([NODE, str(self.driver), str(EXTENSION), str(self.home)], env=env,
                             capture_output=True, text=True, check=False)
        self.assertEqual(out.returncode, 0, out.stderr)
        return json.loads(out.stdout.strip().splitlines()[-1])

    def assert_blocked(self):
        answer = self.call_ls()
        result = answer["result"]
        self.assertIsNotNone(result, "ls ran although env.json did not load")
        self.assertTrue(result["block"])
        self.assertIn(str(self.env_json), result["reason"])
        self.assertNotIn("\n", result["reason"])
        return result["reason"]

    def test_missing_blocks(self):
        self.assertIn("ENOENT", self.assert_blocked())

    @unittest.skipIf(os.geteuid() == 0, "root reads a mode-000 file")
    def test_unreadable_blocks(self):
        self.env_json.write_text((ROOT / "shared" / "env.json").read_text())
        self.env_json.chmod(0)
        self.assertIn("EACCES", self.assert_blocked())

    def test_bad_json_blocks(self):
        self.env_json.write_text("{\n  not json\n")
        self.assert_blocked()

    def test_not_an_object_blocks(self):
        self.env_json.write_text("[]")
        self.assertIn("not a JSON object", self.assert_blocked())

    def test_no_hooks_path_blocks(self):
        self.env_json.write_text(json.dumps({"ENINE_MAIL_STORE": "~/.data/mail"}))
        self.assertIn("GIT_CONFIG_COUNT", self.assert_blocked())
        self.env_json.write_text(json.dumps({"GIT_CONFIG_COUNT": "1", "GIT_CONFIG_KEY_0": "pull.ff",
                                             "GIT_CONFIG_VALUE_0": "only"}))
        self.assertIn("core.hooksPath", self.assert_blocked())

    def test_count_past_the_keys_blocks(self):
        self.env_json.write_text(json.dumps({"GIT_CONFIG_COUNT": "2",
                                             "GIT_CONFIG_KEY_0": "core.hooksPath",
                                             "GIT_CONFIG_VALUE_0": "~/.gantry/git-hooks"}))
        self.assertIn("GIT_CONFIG_KEY_1", self.assert_blocked())

    def test_non_string_value_blocks(self):
        env = json.loads((ROOT / "shared" / "env.json").read_text())
        env["GIT_CONFIG_COUNT"] = 2
        self.env_json.write_text(json.dumps(env))
        self.assertIn("GIT_CONFIG_COUNT", self.assert_blocked())

    def test_shipped_env_runs_and_is_set(self):
        self.env_json.write_text((ROOT / "shared" / "env.json").read_text())
        self.assertEqual(self.call_ls(), {"result": None, "hooksPath": "core.hooksPath"})


if __name__ == "__main__":
    unittest.main()
