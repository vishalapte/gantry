"""How a shell command reads against gantry's allow, ask and deny globs: the one matcher.

Used by guard.py (Codex and Pi) and by Claude Code's compound-command-allow.py. A glob is the
text inside Claude Code's `Bash(...)`: `ls *`, `git push *main*`. `ls *` is matched against
the start of a command part and also covers a bare `ls`, as Claude Code's own matching does.
"""

import json
import re
import shlex
from fnmatch import fnmatchcase
from typing import NamedTuple

PUNCT = "();<>|&\n"
SPLIT = {"&&", "||", ";", "|", "&", "|&", "\n"}
HARMLESS = {(">&", "1"), (">&", "2"), (">", "/dev/null"), (">>", "/dev/null")}


def expands(cmd, i, double):
    """Whether the shell turns the text at cmd[i] into something else before the command runs.

    `$` followed by a name, `{`, `'` or `"` is a parameter expansion or a quoting the matcher
    would read literally; an unquoted `{a,b}` or `{a..b}` is a brace expansion.
    """
    if cmd[i] == "$":
        follow = cmd[i + 1:i + 2]
        return bool(follow) and (follow.isalnum() or follow in "_{'\"@*#?$!-")
    if cmd[i] == "{" and not double:
        close = cmd.find("}", i)
        return close > i and ("," in cmd[i:close] or ".." in cmd[i:close])
    return False


def without_comments(cmd):
    """cmd with its comments cut, or None when the shell would run or expand part of it.

    shlex drops quotes, so the things that depend on them are read here first. A `#` starts a
    comment only at the start of an unquoted word, so `a#b` and `"#"` are text. `$(` or a
    backtick runs a command, and a `$` expansion or a brace expansion changes the words, unless
    single-quoted or escaped; any of them makes the command unreadable.
    """
    out, single, double, word_start, i = [], False, False, True, 0
    while i < len(cmd):
        c = cmd[i]
        if single:
            single = c != "'"
        elif c == "\\":
            out.append(cmd[i:i + 2])
            i, word_start = i + 2, False
            continue
        elif c == "`" or cmd.startswith("$(", i) or expands(cmd, i, double):
            return None
        elif double:
            double = c != '"'
        elif c == "#" and word_start:
            while i < len(cmd) and cmd[i] != "\n":
                i += 1
            continue
        elif c in "'\"":
            single, double = c == "'", c == '"'
        out.append(c)
        word_start = not (single or double) and c in " \t\n;&|()<>"
        i += 1
    return "".join(out)


def commands(cmd):
    """The command split at its operators, each part as its words with quotes removed, or None
    when it is not sure what would run.

    Unsure means a command substitution, a `$` or brace expansion, a subshell, a file redirect
    other than HARMLESS, a heredoc, or an unclosed quote. `git -C <dir>` is dropped from each
    part (without_git_dir).
    """
    cmd = without_comments(cmd)
    if cmd is None:
        return None
    lexer = shlex.shlex(cmd, posix=True, punctuation_chars=PUNCT)
    lexer.whitespace_split, lexer.whitespace, lexer.commenters = True, " \t\r", ""
    try:
        tokens = list(lexer)
    except ValueError:  # an unclosed quote
        return None
    found, words = [], []
    pairs = zip(tokens, tokens[1:] + [""])
    for token, following in pairs:
        if token in SPLIT:
            found.append(words)
            words = []
        elif (token, following) in HARMLESS:
            next(pairs)  # the redirect's target goes with it
        elif set(token) <= set(PUNCT):
            return None
        else:
            words.append(token)
    found.append(words)
    return [without_git_dir(w) for w in found if w]


def without_git_dir(words):
    """`git -C <dir> ...` read as `git ...`, so a rule for `git commit *` covers it and a glob
    never needs a `*` between `-C` and the subcommand, which would match any words there."""
    while len(words) > 3 and words[0] == "git" and words[1] == "-C":
        words = [words[0]] + words[3:]
    return words


class Options(NamedTuple):
    """The options a wrapper takes before the command it runs. A short letter in `short_value`
    and a long name in `long_value` take a value: the rest of the word or the next word."""
    short: str = ""
    short_value: str = ""
    long: frozenset = frozenset()
    long_value: frozenset = frozenset()
    operands: int = 0  # words before the command, such as timeout's duration
    assignments: bool = False  # NAME=VALUE words may sit before the command
    numeric: bool = False  # `-<digits>` is an option, as in `nice -10`
    words: frozenset = frozenset()  # whole words read as options, such as env's `-`


# Commands that run the rest of their words as a command, with the options each takes (GNU and
# BSD). An option not listed makes the wrapper unreadable, and classify() then reads the part
# as it reads one it cannot see.
WRAPPERS = {
    "builtin": Options(),
    "command": Options(short="pvV"),
    "exec": Options(short="cl", short_value="a"),
    "nohup": Options(),
    "nice": Options(short_value="n", long_value=frozenset({"--adjustment"}), numeric=True),
    "time": Options(short="ahlpqv", short_value="fo", long=frozenset(
        {"--append", "--portability", "--quiet", "--verbose"}),
        long_value=frozenset({"--format", "--output"})),
    "timeout": Options(short="v", short_value="ks", long=frozenset(
        {"--foreground", "--preserve-status", "--verbose"}),
        long_value=frozenset({"--kill-after", "--signal"}), operands=1),
    "stdbuf": Options(short_value="eio", long_value=frozenset({"--error", "--input", "--output"})),
    "env": Options(short="0iv", short_value="CPu", long=frozenset(
        {"--debug", "--ignore-environment", "--null"}),
        long_value=frozenset({"--chdir", "--unset"}), assignments=True, words=frozenset({"-"})),
    "sudo": Options(short="AbBEHiKklnNPSsVv", short_value="CDgpRrTtUu", long=frozenset(
        {"--askpass", "--background", "--bell", "--edit", "--list", "--login",
         "--non-interactive", "--preserve-env", "--preserve-groups", "--remove-timestamp",
         "--reset-timestamp", "--set-home", "--shell", "--stdin", "--validate"}),
        long_value=frozenset({"--chdir", "--chroot", "--close-from", "--command-timeout",
                              "--group", "--host", "--other-user", "--prompt", "--role",
                              "--type", "--user"}), assignments=True),
    "doas": Options(short="Lns", short_value="Cu"),
    "xargs": Options(short="0oprtx", short_value="adEIJLnPRsS", long=frozenset(
        {"--exit", "--interactive", "--no-run-if-empty", "--null", "--open-tty", "--verbose"}),
        long_value=frozenset({"--arg-file", "--delimiter", "--eof", "--max-args", "--max-chars",
                              "--max-lines", "--max-procs", "--process-slot-var", "--replace"})),
}
WRAPPERS.update({"g" + name: WRAPPERS[name] for name in ("env", "nice", "nohup", "stdbuf",
                                                        "time", "timeout", "xargs")})
# xargs adds words read from standard input, which no rule can see.
STDIN_ARGS = {"xargs", "gxargs"}
# Commands that run another command whose words they do not take as a plain list.
OPAQUE = {"caffeinate", "chroot", "chrt", "flock", "ionice", "ltrace", "nsenter",
          "parallel", "pkexec", "runuser", "script", "setsid", "ssh", "strace", "su",
          "systemd-run", "taskset", "unbuffer", "unshare", "watch", "coproc"}
SHELLS = {"sh", "bash", "zsh", "dash", "ksh", "mksh", "fish"}
SHELL_LONG = {"--debugger", "--login", "--noediting", "--noprofile", "--norc", "--posix",
              "--restricted", "--verbose"}
SHELL_LONG_VALUE = {"--init-file", "--rcfile"}
# Reserved words a command can follow inside one part: `! x`, `{ x; }`, `if x`, `then x`.
KEYWORDS = {"!", "{", "if", "then", "else", "elif", "while", "until", "do"}
GIT_OPTIONS = {"-p", "-P", "--paginate", "--no-pager", "--bare", "--no-replace-objects",
               "--literal-pathspecs", "--glob-pathspecs", "--noglob-pathspecs",
               "--icase-pathspecs", "--no-optional-locks", "--no-lazy-fetch", "--no-advice",
               "--exec-path"}
GIT_OPTIONS_VALUE = {"-C", "-c", "--git-dir", "--work-tree", "--namespace", "--super-prefix",
                     "--exec-path", "--config-env", "--attr-source", "--list-cmds"}
ASSIGNMENT = re.compile(r"[A-Za-z_][A-Za-z0-9_]*(\[[^]]*\])?\+?=")
# One or more `-C <dir>` after `git` in raw text, the dir bare or quoted (anywhere).
GIT_DIR = re.compile(r"""\bgit(?:\s+-C\s+(?:'[^']*'|"[^"]*"|\S+))+\s+""")
MAX_DEPTH = 4
# The verdict for a part no rule decides: ranked below ask and above allow. classify() hands
# its caller's `default` back in its place.
UNDECIDED = "undecided"


def after_options(spec, args):
    """The words after a wrapper's options, operands and assignments, or None when an option
    is not in `spec` or lacks its value."""
    i = 0
    while i < len(args):
        word = args[i]
        if word == "--":
            i += 1
            break
        if word in spec.words or (spec.numeric and word[1:].isdigit() and word[0] == "-"):
            i += 1
        elif word.startswith("--"):
            name = word.split("=", 1)[0]
            if name in spec.long_value:
                i += 1 if "=" in word else 2
            elif name in spec.long:
                i += 1
            else:
                return None
        elif word.startswith("-") and len(word) > 1:
            for j, letter in enumerate(word[1:], 1):
                if letter in spec.short_value:
                    i += 1 if j < len(word) - 1 else 2
                    break
                if letter not in spec.short:
                    return None
            else:
                i += 1
        else:
            break
    if i > len(args):
        return None
    rest = args[i + spec.operands:] if len(args) >= i + spec.operands else []
    while spec.assignments and rest and ASSIGNMENT.match(rest[0]):
        rest = rest[1:]
    return rest


def after_git_options(words):
    """`git <global options> <subcommand> ...` as `git <subcommand> ...`, or None when an
    option is not known."""
    i = 1
    while i < len(words) and words[i].startswith("-"):
        word = words[i]
        name = word.split("=", 1)[0]
        if "=" in word and name in GIT_OPTIONS_VALUE or word in GIT_OPTIONS:
            i += 1
        elif word in GIT_OPTIONS_VALUE:
            i += 2
        else:
            return None
    return ["git"] + words[i:] if i <= len(words) else None


def shell_script(args):
    """("run", text) when `sh -c <text>` runs text, ("plain", None) for a shell given no `-c`,
    and ("unsure", None) when its options cannot be read."""
    i, has_c = 0, False
    while i < len(args):
        word = args[i]
        if word in ("-", "--"):
            i += 1
            break
        if word in SHELL_LONG:
            i += 1
        elif word in SHELL_LONG_VALUE:
            i += 2
        elif word[:1] in "-+" and len(word) > 1:
            if not word[1:].isalpha():
                return "unsure", None
            has_c = has_c or (word[0] == "-" and "c" in word)
            i += 1 + sum(letter in "oO" for letter in word[1:])
        else:
            break
    if not has_c:
        return "plain", None
    return ("run", args[i]) if i < len(args) else ("unsure", None)


def unwrap(words):
    """What a part runs, read through the words in front of it.

    Returns (layers, script, sure). `layers` holds each reading of the part as (words,
    vouches), outermost first: `nice -n 5 FOO=1 git push` reads as itself, then `FOO=1 git
    push`, then `git push`. A reading that vouches must match an allow rule for the part to be
    allowed; a path's basename (`/usr/bin/git` read as `git`) does not, since `./bin/x` and `x`
    are different programs. `script` is the shell text `sh -c` or `eval` runs. `sure` is False
    when a wrapper's words cannot be read or add words no rule sees, as `xargs` does.
    """
    layers, sure = [(words, True)], True
    while words:
        head = words[0]
        if "/" in head and head.rsplit("/", 1)[1] and not ASSIGNMENT.match(head):
            words = [head.rsplit("/", 1)[1]] + words[1:]
            layers.append((words, False))
            head = words[0]
        if head in KEYWORDS or head.isdigit() or ASSIGNMENT.match(head):
            rest = words[1:]  # a digit is left from a redirect such as `2>/dev/null`
        elif head in WRAPPERS:
            rest = after_options(WRAPPERS[head], words[1:])
            sure = sure and head not in STDIN_ARGS
        elif head == "git" and len(words) > 1 and words[1].startswith("-"):
            rest = after_git_options(words)
        elif head == "eval":
            return layers, " ".join(words[1:]), sure
        elif head in SHELLS:
            how, script = shell_script(words[1:])
            return layers, script, sure and how != "unsure"
        else:
            return layers, None, sure and head not in OPAQUE
        if rest is None:
            return layers, None, False
        if not rest or rest == words:
            break
        words = rest
        layers.append((words, True))
    return layers, None, sure


def anywhere(text, globs):
    """The first glob found anywhere in `text`, or in `text` with each `git -C <dir>` read as
    `git` (without_git_dir on raw text), or None."""
    texts = (text, GIT_DIR.sub("git ", text))
    return next((g for g in globs for t in texts if fnmatchcase(t + " ", "*" + g + "*")), None)


def judge(words, allow, ask, deny, depth):
    """("deny" | "ask" | "allow" | UNDECIDED, reason) for one part, read through its wrappers
    (unwrap)."""
    part = " ".join(words)
    skipped = skipping(words, depth)
    if skipped is not None:
        return "deny", skipped
    layers, script, sure = unwrap(words)
    texts = [" ".join(w) for w, _ in layers]
    inner = (classify(script, allow, ask, deny, depth + 1, UNDECIDED) if script is not None
             else None)
    for key, globs in (("deny", deny), ("ask", ask)):
        for text in texts:
            hit = next((g for g in globs if matches(text, [g])), None)
            if hit is not None:
                return key, f"`{text}` matches {key} `{hit}*`"
        # A part it cannot read is searched as text: its words joined as they are, and joined
        # with their quotes put back, so `ssh h git -C '/a b' push` still holds `git push`.
        hit = None if sure else anywhere(part, globs) or anywhere(shlex.join(words), globs)
        if hit is not None:
            return key, f"`{part}` runs a command it cannot read and holds {key} `{hit}*`"
        if inner is not None and inner[0] == key:
            return key, f"`{part}` runs `{script}`: {inner[1]}"
    if not sure:
        return UNDECIDED, f"cannot tell what `{part}` runs"
    if inner is not None and inner[0] == UNDECIDED:
        return UNDECIDED, f"`{part}` runs `{script}`: {inner[1]}"
    if all(matches(text, allow) for text, (_, vouches) in zip(texts, layers) if vouches):
        return "allow", "every part matches an allow rule"
    return UNDECIDED, "no allow rule matches every part"


# git commit's options that take a value, from `git commit -h` (git 2.50.1). A short one takes
# the rest of its word, or the next word when it ends its word (True); -S and -u take only the
# rest of the word (False). A long one takes the next word unless written `--<name>=<value>`.
SHORT_VALUE = {"m": True, "F": True, "c": True, "C": True, "t": True, "S": False, "u": False}
LONG_VALUE = {"--message", "--file", "--author", "--date", "--template", "--reuse-message",
              "--reedit-message", "--fixup", "--squash", "--trailer", "--cleanup",
              "--pathspec-from-file"}


def skips_hooks(words):
    """Why `git commit` with these words skips the commit hooks through a short-option cluster
    holding `n`, such as `-qn`, or None. The deny globs catch `-n` and `--no-verify`.

    The words are read as git reads them, up to `--`: a value an option takes is not read as
    options, so `-qmn` and `-m -qn` carry the messages `n` and `-qn`.
    """
    if words[:2] != ["git", "commit"]:
        return None
    rest = iter(words[2:])
    for word in rest:
        if word == "--":
            return None
        if word in LONG_VALUE:
            next(rest, None)
        if word.startswith("--") or not word.startswith("-"):
            continue
        for i, letter in enumerate(word[1:], 1):
            if letter == "n":
                return f"`{word}` holds -n, which skips the hooks"
            if letter in SHORT_VALUE:
                if SHORT_VALUE[letter] and i == len(word) - 1:
                    next(rest, None)
                break
    return None


def skipping(words, depth=0):
    """Why a part skips the commit hooks on any reading of it (unwrap), the text `sh -c` or
    `eval` runs included, or None: `timeout 5 git commit -qn` skips them as `git commit -qn`
    does."""
    layers, script, _ = unwrap(words)
    for layer, _ in layers:
        reason = skips_hooks(layer)
        if reason is not None:
            return f"`{' '.join(layer)}`: {reason}"
    if script is not None and depth < MAX_DEPTH:
        for inner in commands(script) or []:
            reason = skipping(inner, depth + 1)
            if reason is not None:
                return reason
    return None


def matches(part, patterns):
    # The appended space lets `ls *` cover a bare `ls` but not `lsof`.
    return any(fnmatchcase(part + " ", pattern + "*") for pattern in patterns)


def normalize(glob):
    """The glob as matches() reads it: a trailing `*` or `:*` is implied."""
    return glob.removesuffix("*").removesuffix(":")


def load(path):
    """`{"allow": [...], "ask": [...], "deny": [...]}` from a permissions.json, normalized."""
    data = json.loads(path.read_text())
    return {key: [normalize(g) for g in data.get(key, [])] for key in ("allow", "ask", "deny")}


def classify(command, allow, ask, deny, depth=0, default="ask"):
    """("deny" | "ask" | "allow" | default, reason) for `command`. Deny wins over ask, ask over
    a part no rule decides, and that over allow.

    Each part is read through the wrappers, assignments and reserved words in front of it
    (unwrap): a rule matching any reading applies, and the part is allowed only when every
    reading that vouches matches an allow rule, so `timeout 5 x` runs only when both
    `timeout *` and `x` are allowed. The text `sh -c` or `eval` runs is classified the same way.

    A command whose parts cannot all be seen (a `$(...)`, a `$` or brace expansion, a
    subshell, a file redirect, a heredoc, an unclosed quote), or a part whose wrapper cannot
    be read, is denied when a deny glob appears anywhere in its text, asks when an ask glob
    does, and is left undecided otherwise. A part that skips the commit hooks on any reading
    (skipping) is denied. A command with no allow rule for every part is undecided.

    Undecided returns `default`: "ask" for guard.py, which asks for what no rule decides, and
    None for Claude Code's hook, which leaves it to Claude Code.
    """
    found = commands(command) if depth <= MAX_DEPTH else None
    if not found:
        for key, globs in (("deny", deny), ("ask", ask)):
            hit = anywhere(command, globs)
            if hit is not None:
                return key, f"matches {key} `{hit}*`"
        return default, "not every command it runs can be read"
    verdicts = [judge(words, allow, ask, deny, depth) for words in found]
    for key in ("deny", "ask", UNDECIDED):
        hit = next((v for v in verdicts if v[0] == key), None)
        if hit is not None:
            return (default, hit[1]) if key == UNDECIDED else hit
    return "allow", "every part matches an allow rule"
