#!/usr/bin/env python3.14
"""PreToolUse hook: auto-allow a compound Bash command (`a && b`, `a | b`, `a; b`) when every
part matches an `allow` rule and no part matches a `deny` or `ask` rule.

Claude Code prompts for a compound command even when each part is allowed on its own; this
hook answers that prompt. When it is not sure, it prints nothing and Claude Code decides as it
would without the hook: prompt, block, or allow. README.md, "Compound commands", states the
rule, and test_compound_allow.py holds the examples of what should pass and what should not.

Rules come from ~/.claude/settings.json and the project's .claude/settings.json and
.claude/settings.local.json. The decision is gantry's one matcher, permissions.classify in
~/.gantry/hooks/permissions.py, which reads each part through the wrappers in front of it
(`timeout`, `env`, `FOO=1`, `sh -c` and the rest); the hook approves only what it allows.
When that file is missing the hook prints nothing.

It also denies any command with a part that skips the commit hooks through a short-option
cluster such as `git commit -qn`, read through any wrapper in front of it (permissions.skipping).
No `Bash(...)` glob can tell that cluster from `--no-edit`, so the allow rule `git commit *`
would run it, and Claude Code lets a hook's deny stop a call an allow rule matches.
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
    try:
        # pylint: disable-next=import-outside-toplevel
        from permissions import classify, commands, skipping
    except ImportError:
        return
    try:
        event = json.load(sys.stdin)
        command = event["tool_input"]["command"]
    except (ValueError, KeyError, TypeError):
        return
    found = commands(command) if isinstance(command, str) and command else None
    if not found:
        return
    skipped = next(filter(None, (skipping(words) for words in found)), None)
    if skipped:
        decide("deny", skipped)
        return
    cwd = Path(event.get("cwd") or ".")
    allow = rules(cwd, "allow")
    if not allow:
        return
    decision, _ = classify(command, allow, rules(cwd, "ask"), rules(cwd, "deny"))
    if decision == "allow":
        decide("allow", "Every part of the compound command matches an allow rule, and none a "
                        "deny or ask rule")


def decide(decision, reason):
    print(json.dumps({"hookSpecificOutput": {
        "hookEventName": "PreToolUse",
        "permissionDecision": decision,
        "permissionDecisionReason": reason,
    }}))


if __name__ == "__main__":
    main()
