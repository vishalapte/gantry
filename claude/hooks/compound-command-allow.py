#!/usr/bin/env python3.14
"""PreToolUse hook: gantry's verdict for a Bash command (deny, ask or allow), from the same
matcher Codex and Pi use, on top of Claude Code's own permission rules.

The decision is permissions.classify in ~/.gantry/hooks/permissions.py. It reads each part of
a compound command (`a && b`, `a | b`, `a; b`) through the wrappers in front of it (`timeout`,
`env`, `FOO=1`, `sh -c` and the rest), reads `git -C <dir>` as `git`, and denies a part that
skips the commit hooks through a short-option cluster such as `git commit -qn`. Claude Code's
own globs see none of that: they miss `env gh pr merge 1`, prompt for an allowed `a && b`, and
cannot tell `-qn` from `--no-edit`. A hook's deny or ask always applies; its allow applies
only where no deny or ask rule of Claude Code's matches.

Rules come from ~/.claude/settings.json and the project's .claude/settings.json and
.claude/settings.local.json. When no rule decides a command, the hook prints nothing and Claude
Code decides as it would without the hook. README.md, "Compound commands", states the rule, and
test_compound_allow.py holds the examples.

When permissions.py is missing or the hook fails, it exits non-zero and Claude Code blocks the
call (`"onFailure": "block"` in settings.json). An event with no command text is not a Bash
call this hook judges, and it prints nothing.
"""

import json
import sys
from pathlib import Path

GANTRY_HOOKS = Path.home() / ".gantry" / "hooks"


def rules(cwd, key):
    """The Bash patterns under `permissions.<key>` in every settings file that applies."""
    found = []
    for path in (Path.home() / ".claude/settings.json", cwd / ".claude/settings.json",
                 cwd / ".claude/settings.local.json"):
        try:
            entries = json.loads(path.read_text()).get("permissions", {}).get(key, [])
        except (OSError, ValueError, AttributeError):
            continue
        for rule in entries:
            if isinstance(rule, str) and rule.startswith("Bash(") and rule.endswith(")"):
                found.append(rule[5:-1].removesuffix("*").removesuffix(":"))
    return found


def main():
    sys.path.insert(0, str(GANTRY_HOOKS))
    from permissions import classify  # pylint: disable=import-outside-toplevel
    try:
        event = json.load(sys.stdin)
        command = event["tool_input"]["command"]
    except (ValueError, KeyError, TypeError):
        return
    if not isinstance(command, str):
        return
    cwd = Path(event.get("cwd") or ".")
    decision, reason = classify(command, rules(cwd, "allow"), rules(cwd, "ask"),
                                rules(cwd, "deny"), default=None)
    if decision is not None:
        decide(decision, f"gantry: {reason}")


def decide(decision, reason):
    print(json.dumps({"hookSpecificOutput": {
        "hookEventName": "PreToolUse",
        "permissionDecision": decision,
        "permissionDecisionReason": reason,
    }}))


if __name__ == "__main__":
    main()
