#!/usr/bin/env python3
"""PreToolUse safety guard for the TPO harness (stdlib only, Python 3.9+).

Reads the hook payload on stdin. Prints a JSON deny decision when a tool call
breaks a harness safety rule, or an ask decision when the user must confirm it
(every `git push`, forced removals); prints nothing (no decision) otherwise.

The guard is a no-op unless the project opted in with `.harness/config.yaml`,
because plugin hooks fire in every session where the plugin is enabled.

It is a best-effort second layer behind the deny rules in the project's
`.claude/settings.json`. Known limits (see docs/DESIGN.md 8b): it cannot see
what a script file does once written and then run, and it does not apply to
sessions without the plugin.
"""
from __future__ import annotations

import fnmatch
import json
import os
import re
import shlex
import subprocess
import sys
from typing import Callable, List, Optional

DEFAULT_PROTECTED = ("main", "master")
BRANCH_PREFIX_KEY = re.compile(r"""^\s*branch_prefix\s*:\s*["']?([^"'\s#]+)""")
MAX_DEPTH = 5

SHELLS = {"bash", "sh", "zsh", "dash", "ksh", "fish"}
INLINE_INTERPRETERS = {"python", "python3", "node", "perl", "ruby", "php", "deno", "bun"}


# Words that start or end a compound command. In command position they are not the program to run
# (`if true; then git push origin main; fi` runs git), so the tokenizer drops them and the command that
# follows is judged on its own. Quoted or escaped they are ordinary words.
SHELL_KEYWORDS = {"if", "then", "elif", "else", "fi", "while", "until", "do", "done", "for", "case", "esac",
                  "function", "select", "coproc", "{", "}", "!"}


class Deny(Exception):
    """Raised with a human-readable reason when a call must be blocked."""


class Cmd:
    def __init__(self, words: List[str], after_pipe: bool, heredoc: bool, compound: bool = False) -> None:
        self.words = words
        self.after_pipe = after_pipe
        self.heredoc = heredoc
        self.compound = compound  # a control-flow keyword (if, for, {, !...) came before it in this line


# --------------------------------------------------------------------------
# Shell tokenizer: words per simple command, recursing into $(...) and `...`.
# Heredoc bodies are skipped (only their $(...) substitutions are inspected).
# --------------------------------------------------------------------------
class _Parser:
    def __init__(self, s: str, depth: int, out: List[Cmd]) -> None:
        if depth > MAX_DEPTH:
            raise Deny("command nesting is too deep to inspect")
        self.s = s
        self.i = 0
        self.depth = depth
        self.out = out
        self.words: List[str] = []
        self.buf: List[str] = []
        self.in_word = False
        self.word_quoted = False  # part of the current word was quoted or escaped
        self.skip_name = False    # the next word is a function's name (`function f { ...; }`)
        self.compound = False     # a keyword was dropped
        self.after_pipe = False
        self.heredoc = False
        self.pending: List[tuple] = []  # (delimiter, quoted)
        self.seps = 0  # command separators seen: newline, ; | & ( )

    def end_word(self) -> None:
        if self.in_word:
            word = "".join(self.buf)
            if not self.words and not self.word_quoted and self.skip_name:
                self.skip_name = False
            elif not self.words and not self.word_quoted and word in SHELL_KEYWORDS:
                self.skip_name = word == "function"
                self.compound = True
            else:
                self.words.append(word)
            self.buf = []
            self.in_word = False
            self.word_quoted = False

    def end_cmd(self, pipe: bool = False) -> None:
        self.end_word()
        if self.words:
            self.out.append(Cmd(self.words, self.after_pipe, self.heredoc, self.compound))
        self.words = []
        self.heredoc = False
        self.after_pipe = pipe

    def substitute(self, closer: str) -> None:
        sub = _Parser(self.s, self.depth + 1, self.out)
        sub.i = self.i
        sub.run(closer)
        self.i = sub.i
        self.compound = self.compound or sub.compound
        self.buf.append("$(subst)")  # '$' marks an unresolvable value for the rules
        self.in_word = True

    def arithmetic(self) -> None:
        """Skip an arithmetic expansion $(( ... )); substitutions inside it are still inspected."""
        s, n = self.s, len(self.s)
        self.i += 3
        depth = 2
        while self.i < n:
            ch = s[self.i]
            if ch == "`":
                self.i += 1
                self.substitute("`")
                self.buf.pop()
            elif ch == "$" and s.startswith("$(", self.i) and not s.startswith("$((", self.i):
                self.i += 2
                self.substitute(")")
                self.buf.pop()
            elif ch == "(":
                depth += 1
                self.i += 1
            elif ch == ")":
                depth -= 1
                self.i += 1
                if depth == 0:
                    self.buf.append("$(arith)")
                    self.in_word = True
                    return
            else:
                self.i += 1
        raise Deny("unbalanced arithmetic expansion; cannot inspect the command")

    def double_quoted(self) -> None:
        s, n = self.s, len(self.s)
        self.i += 1
        self.in_word = True
        self.word_quoted = True
        while self.i < n:
            ch = s[self.i]
            if ch == '"':
                self.i += 1
                return
            if ch == "\\" and self.i + 1 < n and s[self.i + 1] in '"\\$`\n':
                if s[self.i + 1] != "\n":
                    self.buf.append(s[self.i + 1])
                self.i += 2
            elif ch == "`":
                self.i += 1
                self.substitute("`")
            elif ch == "$" and s.startswith("$((", self.i):
                self.arithmetic()
            elif ch == "$" and s.startswith("$(", self.i):
                self.i += 2
                self.substitute(")")
            else:
                self.buf.append(ch)
                self.i += 1
        raise Deny("unbalanced double quote; cannot inspect the command")

    def read_heredoc_start(self) -> None:
        s, n = self.s, len(self.s)
        self.i += 2
        if self.i < n and s[self.i] == "-":
            self.i += 1
        while self.i < n and s[self.i] in " \t":
            self.i += 1
        delim, quoted = [], False
        while self.i < n and s[self.i] not in " \t\n;|&()<>":
            ch = s[self.i]
            if ch in "'\"":
                quoted = True
                end = s.find(ch, self.i + 1)
                if end < 0:
                    raise Deny("unbalanced quote in heredoc delimiter")
                delim.append(s[self.i + 1:end])
                self.i = end + 1
            elif ch == "\\":
                quoted = True
                self.i += 1
            else:
                delim.append(ch)
                self.i += 1
        self.pending.append(("".join(delim), quoted))
        self.heredoc = True

    def read_heredoc_bodies(self) -> None:
        s, n = self.s, len(self.s)
        for delim, quoted in self.pending:
            body_start = self.i
            while self.i < n:
                end = s.find("\n", self.i)
                line = s[self.i:] if end < 0 else s[self.i:end]
                self.i = n if end < 0 else end + 1
                if line.strip() == delim:
                    body = s[body_start:self.i - len(line) - (0 if end < 0 else 1)]
                    break
            else:
                body = s[body_start:]
            if not quoted:
                self.scan_substitutions(body)
        self.pending = []

    def scan_substitutions(self, text: str) -> None:
        j, n = 0, len(text)
        while j < n:
            ch = text[j]
            if ch == "\\":
                j += 2
            elif ch == "$" and text.startswith("$(", j) and not text.startswith("$((", j):
                sub = _Parser(text, self.depth + 1, self.out)
                sub.i = j + 2
                sub.run(")")
                j = sub.i
            elif ch == "`":
                sub = _Parser(text, self.depth + 1, self.out)
                sub.i = j + 1
                sub.run("`")
                j = sub.i
            else:
                j += 1

    def run(self, closer: Optional[str] = None) -> None:
        s, n = self.s, len(self.s)
        while self.i < n:
            c = s[self.i]
            if closer == "`" and c == "`":
                self.i += 1
                self.end_cmd()
                return
            if closer == ")" and c == ")":
                self.i += 1
                self.end_cmd()
                return
            if c in " \t":
                self.end_word()
                self.i += 1
            elif c == "\n":
                self.seps += 1
                self.end_cmd()
                self.i += 1
                if self.pending:
                    self.read_heredoc_bodies()
            elif c == "#" and not self.in_word:
                end = s.find("\n", self.i)
                self.i = n if end < 0 else end
            elif c == ";":
                self.seps += 1
                self.end_cmd()
                self.i += 1
            elif c == "|":
                self.seps += 1
                pipe = not s.startswith("||", self.i)
                self.i += 1 if pipe else 2
                if pipe and self.i < n and s[self.i] == "&":
                    self.i += 1
                self.end_cmd(pipe=pipe)
            elif c == "&":
                prev = s[self.i - 1] if self.i > 0 else ""
                nxt = s[self.i + 1] if self.i + 1 < n else ""
                if prev == ">" or nxt == ">":  # 2>&1, &>file
                    self.buf.append(c)
                    self.in_word = True
                    self.i += 1
                else:
                    self.seps += 1
                    self.i += 2 if nxt == "&" else 1
                    self.end_cmd()
            elif c in "()":
                self.seps += 1
                self.end_cmd()
                self.i += 1
            elif c == "<" and s.startswith("<<", self.i) and not s.startswith("<<<", self.i):
                self.read_heredoc_start()
            elif c == "\\":
                if self.i + 1 < n:
                    if s[self.i + 1] != "\n":
                        self.buf.append(s[self.i + 1])
                        self.in_word = True
                        self.word_quoted = True
                    self.i += 2
                else:
                    self.i += 1
            elif c == "'":
                end = s.find("'", self.i + 1)
                if end < 0:
                    raise Deny("unbalanced single quote; cannot inspect the command")
                self.buf.append(s[self.i + 1:end])
                self.in_word = True
                self.word_quoted = True
                self.i = end + 1
            elif c == '"':
                self.double_quoted()
            elif c == "`":
                self.i += 1
                self.substitute("`")
            elif c == "$" and s.startswith("$((", self.i):
                self.arithmetic()
            elif c == "$" and s.startswith("$(", self.i):
                self.i += 2
                self.substitute(")")
            else:
                self.buf.append(c)
                self.in_word = True
                self.i += 1
        if closer is not None:
            raise Deny("unbalanced command substitution; cannot inspect the command")
        self.end_cmd()


def parse(command: str, depth: int = 0) -> List[Cmd]:
    out: List[Cmd] = []
    _Parser(command, depth, out).run()
    return out


def parse_simple(command: str) -> Optional[List[str]]:
    """The words of `command` when it is exactly one simple command: no `;`, `&&`, `||`, `|`, `&`,
    newline or subshell, no `$(...)` or backticks, no heredoc. None otherwise (or when it cannot be read)."""
    out: List[Cmd] = []
    try:
        p = _Parser(command.strip(), 0, out)
        p.run()
    except Deny:
        return None
    if len(out) != 1 or p.seps or out[0].heredoc:
        return None
    return out[0].words


# --------------------------------------------------------------------------
# Rules
# --------------------------------------------------------------------------
class Ctx:
    def __init__(self, cwd: str, branch_fn: Callable[[str], Optional[str]],
                 protected: tuple = DEFAULT_PROTECTED, deny_paths: tuple = (),
                 gate_check: Optional[Callable[[str], tuple]] = None,
                 unattended: bool = False, branch_prefix: Optional[str] = None,
                 change_check: Optional[Callable[[str], tuple]] = None) -> None:
        # No one can answer a prompt: a push is silent for the agent's own branch and denied otherwise.
        self.unattended = unattended
        self.branch_prefix = branch_prefix
        self.cwd = cwd
        self.origin_cwd = cwd  # where the session runs; `cd` and `git -C` move `cwd`, not this
        self.branch_fn = branch_fn
        self.protected = protected
        self.deny_paths = deny_paths
        # cwd -> (ok, reason): were the project's gates run and passing before this push or PR?
        self.gate_check = gate_check
        # cwd -> (ok, description): did the branch change protected files or delete tests?
        self.change_check = change_check
        self.asks: List[str] = []  # actions that need the user's confirmation, not a refusal
        self.control_flow = False  # the line used if/for/while/{ }/! around its commands


def real_branch(cwd: str) -> Optional[str]:
    try:
        r = subprocess.run(
            ["git", "-C", cwd, "rev-parse", "--abbrev-ref", "HEAD"],
            capture_output=True, text=True, timeout=3,
        )
    except Exception:
        return None
    name = r.stdout.strip()
    return name if r.returncode == 0 and name and name != "HEAD" else None


ENV_ASSIGN = re.compile(r"^[A-Za-z_][A-Za-z0-9_]*=")
WRAPPERS = {"sudo", "doas", "command", "builtin", "exec", "time", "nohup", "nice",
            "ionice", "stdbuf", "setsid", "caffeinate", "unbuffer", "timeout"}
WRAPPER_VALUE_OPTS = {"sudo": {"-u", "-g", "-h", "-p", "-C", "-D"}, "doas": {"-u", "-C"},
                      "nice": {"-n"}, "ionice": {"-c", "-n", "-p"}, "stdbuf": set(),
                      "timeout": {"-s", "-k"}}
XARGS_VALUE_OPTS = {"-n", "-I", "-L", "-P", "-s", "-d", "-E", "-a", "-J"}


# A redirection word: group 2 is a descriptor copy (2>&1), which takes no target; group 3 is an attached target.
REDIRECT = re.compile(r"^(?:\d*|&)(?:>>|>\||>|<)(&(?:\d+|-))?&?(.*)$")


def without_redirects(words: List[str]) -> List[str]:
    out: List[str] = []
    skip_target = False
    for word in words:
        m = REDIRECT.match(word)
        if skip_target:
            skip_target = False
        elif m:
            skip_target = not m.group(1) and not m.group(2)
        else:
            out.append(word)
    return out


def strip_wrappers(words: List[str]) -> List[str]:
    w = list(words)
    while w:
        if ENV_ASSIGN.match(w[0]):
            w.pop(0)
            continue
        if w[0] in SHELL_KEYWORDS:  # `time { git push origin main; }`
            w.pop(0)
            continue
        m = REDIRECT.match(w[0])
        if m:  # `2>/dev/null git push`: a redirection in front of the command does not make it the command
            w.pop(0)
            if not m.group(1) and not m.group(2) and w:
                w.pop(0)
            continue
        exe = os.path.basename(w[0])
        if exe == "env":
            w.pop(0)
            only_help = False
            while w and (w[0].startswith("-") or ENV_ASSIGN.match(w[0])):
                opt = w.pop(0)
                only_help = only_help or opt in ("--help", "--version")
                if opt in ("-u", "-C", "-S") and w:
                    w.pop(0)
            # With no command to run, env prints the environment (env -0, env > file, env FOO=1).
            if not without_redirects(w):
                return [] if only_help else ["printenv"]
            continue
        if exe == "xargs":
            w.pop(0)
            while w and w[0].startswith("-"):
                opt = w.pop(0)
                if opt in XARGS_VALUE_OPTS and w:
                    w.pop(0)
            continue
        if exe in WRAPPERS:
            w.pop(0)
            value_opts = WRAPPER_VALUE_OPTS.get(exe, set())
            while w and w[0].startswith("-"):
                opt = w.pop(0)
                if opt in value_opts and w:
                    w.pop(0)
            if exe == "timeout" and w and re.match(r"^\d", w[0]):
                w.pop(0)
            continue
        break
    return w


def _shlex_split(text: str) -> List[str]:
    try:
        return shlex.split(text)
    except ValueError:
        raise Deny("cannot read the alias definition")


def flags_of(args: List[str]) -> List[str]:
    return [a for a in args if a.startswith("-") and a != "-"]


def _has_flag(flags: List[str], long: Optional[str] = None, short: Optional[str] = None) -> bool:
    """True when `flags` holds `--long`, `--long=value`, `-s` or `-s` inside a group such as `-ab`."""
    for f in flags:
        if long and (f == long or f.startswith(long + "=")):
            return True
        if short and f.startswith("-") and not f.startswith("--") and short in f[1:]:
            return True
    return False


def deny_if_protected_push(spec: str, ctx: Ctx, cwd: str) -> None:
    if "$" in spec:
        raise Deny("push target is built from a variable or substitution; write the branch name literally")
    if spec.startswith("+"):
        raise Deny("force-push refspec (+) is not allowed")
    if "*" in spec:
        raise Deny("wildcard refspec could update protected branches")
    if spec.startswith(":"):
        raise Deny("deleting a remote branch is not allowed")
    dst = spec.split(":", 1)[1] if ":" in spec else spec
    if dst.startswith("refs/heads/"):
        dst = dst[len("refs/heads/"):]
    if dst == "HEAD":
        dst = ctx.branch_fn(cwd) or ""
    if dst in ctx.protected:
        raise Deny("pushing to protected branch '%s' is not allowed; open a PR instead" % dst)


def _short_flag_letters(flags: List[str]) -> str:
    return "".join(f[1:] for f in flags if not f.startswith("--"))


def branch_force_delete(flags: List[str]) -> bool:
    """`git branch -D`, or -d/--delete combined with -f/--force (the same thing)."""
    short = _short_flag_letters(flags)
    deleting = "d" in short or "--delete" in flags
    forcing = "f" in short or "--force" in flags
    return "D" in short or (deleting and forcing)


def worktree_force_remove(pos: List[str], flags: List[str]) -> bool:
    return bool(pos) and pos[0] == "remove" and ("f" in _short_flag_letters(flags) or "--force" in flags)


def require_gate_evidence(ctx: Ctx, cwd: str) -> None:
    if ctx.gate_check is None:
        return
    ok, reason = ctx.gate_check(cwd)
    if not ok:
        raise Deny("gates are not verified: " + reason)


def require_unchanged_gates(ctx: Ctx, cwd: str) -> None:
    """A run that changed what its gates run, or deleted a test, has gates that prove nothing.
    Unattended it may not push or open a PR (a person reviews it); interactively the push prompt says so."""
    if ctx.change_check is None:
        return
    ok, reason = ctx.change_check(cwd)
    if ok:
        return
    if ctx.unattended:
        raise Deny("protected files changed: this run %s. Stop with needs-human (protected-change): "
                   "a person must review it" % reason)
    ctx.asks.append("this branch %s; check that no test was weakened" % reason)


def require_own_branch(specs: List[str], ctx: Ctx, cwd: str, strict: bool) -> None:
    """The gate record is the current branch's. A push of another branch (`git push origin harness/other`,
    `HEAD:harness/other`, `other:harness/other`) would publish commits no gate has seen."""
    cur = ctx.branch_fn(cwd) or ""
    for spec in without_redirects(specs):
        src, _, dst = spec.partition(":")
        dst = dst or src
        for prefix in ("refs/heads/",):
            src = src[len(prefix):] if src.startswith(prefix) else src
            dst = dst[len(prefix):] if dst.startswith(prefix) else dst
        if dst == "HEAD" or (dst == cur and src in ("HEAD", cur, "")):
            continue
        msg = "pushes '%s' (from '%s'), not the current branch '%s'; gates were checked for the current branch only" % (dst, src, cur)
        if strict:
            raise Deny("git push " + msg)
        ctx.asks.append("git push " + msg)


def require_unattended_push(global_args: List[str], rest: List[str], ctx: Ctx) -> None:
    """Allow only `git [-C dir] push [-u] origin <branch_prefix>name` when no one can answer a prompt.

    The profile's allow rule ends in `*`, which also matches more arguments, so the shape is checked here.
    """
    words = without_redirects(rest)
    if words[:1] in (["-u"], ["--set-upstream"]):
        words = words[1:]
    prefix = ctx.branch_prefix
    plain_options = all(a == "-C" for a in global_args[::2]) and len(global_args) % 2 == 0
    if not (prefix and plain_options and len(words) == 2 and words[0] == "origin"
            and words[1].startswith(prefix) and len(words[1]) > len(prefix)
            and not any(c in words[1] for c in ":+$`*?")):
        raise Deny("unattended runs may only run `git push -u origin %s<name>` (git.branch_prefix)"
                   % (prefix or "<branch_prefix>"))


# Options before the subcommand that unattended runs may use. Every other one (`-c core.fsmonitor=...`,
# `--exec-path`, `--git-dir`, `--config-env`, ...) can make git run a program or read other settings.
UNATTENDED_GIT_CONFIG_KEYS = ("user.name", "user.email")
UNATTENDED_GIT_FLAGS = ("--no-pager", "--no-optional-locks", "-P", "--no-replace-objects")
# Variables that change what git runs or which settings it reads.
RISKY_GIT_ENV = re.compile(r"^(GIT_CONFIG\w*|GIT_EXEC_PATH|GIT_DIR|GIT_WORK_TREE|GIT_SSH\w*|GIT_ASKPASS|"
                           r"GIT_EXTERNAL_DIFF|GIT_PAGER|GIT_EDITOR|GIT_SEQUENCE_EDITOR|GIT_PROXY_COMMAND)=")


def require_plain_git_options(global_args: List[str]) -> None:
    """Unattended: only `-C dir`, `-c user.name|user.email=...` and a few harmless flags precede the subcommand.

    The profile's rules end in `*`, so an option in front of the subcommand would be approved with them."""
    i = 0
    while i < len(global_args):
        a = global_args[i]
        if a == "-C" and i + 1 < len(global_args):
            i += 2
        elif a == "-c" and i + 1 < len(global_args) \
                and global_args[i + 1].split("=", 1)[0].lower() in UNATTENDED_GIT_CONFIG_KEYS:
            i += 2
        elif a in UNATTENDED_GIT_FLAGS:
            i += 1
        else:
            raise Deny("unattended runs may not pass `git %s` before the subcommand: it can make git run "
                       "a program (only -C, -c user.name/user.email and --no-pager are allowed)" % a)


# git's own commands. Anything else is an alias or an external `git-<name>` program, which the guard
# cannot judge: an alias is looked up and judged as what it expands to, the rest is refused.
GIT_COMMANDS = set("""add am annotate apply archive bisect blame branch bundle cat-file check-attr check-ignore
check-ref-format checkout checkout-index cherry cherry-pick clean clone column commit commit-graph commit-tree config
count-objects describe diff diff-files diff-index diff-tree difftool fast-export fast-import fetch filter-branch
fmt-merge-msg for-each-ref format-patch fsck gc grep hash-object help init interpret-trailers log ls-files ls-remote
ls-tree maintenance mailinfo mailsplit merge merge-base merge-file merge-tree mergetool mktag mktree mv name-rev notes
pack-objects pack-refs patch-id prune pull push range-diff read-tree rebase reflog remote repack replace request-pull
rerere reset restore rev-list rev-parse revert rm send-email shortlog show show-branch show-ref sparse-checkout stash
status submodule switch symbolic-ref tag update-index update-ref var verify-commit verify-tag version whatchanged
worktree write-tree lfs""".split())
GIT_CONFIG_READ_FLAGS = ("--get", "--get-all", "--get-regexp", "--list", "-l", "--show-origin", "--show-scope",
                         "--name-only")
# Settings that make git run a program, change where it sends things or redefine its commands.
DANGEROUS_GIT_CONFIG = re.compile(
    r"^(alias\..*|core\.(fsmonitor|hookspath|sshcommand|pager|editor|askpass|gitproxy|attributesfile|"
    r"excludesfile)|credential\..*|diff\.external|diff\..*\.(command|textconv)|merge\..*\.driver|"
    r"filter\..*\.(clean|smudge|process)|gpg\.program|gpg\..*\.program|sequence\.editor|sendemail\..*|"
    r"url\..*\.(insteadof|pushinsteadof)|remote\..*\.(receivepack|uploadpack|url|pushurl|proxy)|"
    r"http\..*|protocol\..*|include\.path|includeif\..*|uploadpack\..*|receive\..*|pager\..*|"
    r"core\.worktree|safe\..*|init\.templatedir|fetch\.fsck.*|submodule\..*\.update)$", re.I)


def check_git_options(global_args: List[str]) -> None:
    """Options before the subcommand that make git run a program or read other settings, in any mode.
    (`-c user.name/user.email`, `-C`, `--no-pager` and the like stay allowed.)"""
    i = 0
    while i < len(global_args):
        a = global_args[i]
        if a in ("-c", "--config-env") and i + 1 < len(global_args):
            key = global_args[i + 1].split("=", 1)[0]
            if a == "--config-env" or DANGEROUS_GIT_CONFIG.match(key):
                raise Deny("`git %s %s` can make git run a program or change what it runs; set it in the "
                           "project's own config instead" % (a, key))
            i += 2
        elif a.startswith("--config-env=") or a.startswith("--exec-path") or a.startswith("--git-dir") \
                or a.startswith("--work-tree") or a == "--super-prefix":
            raise Deny("`git %s` can make git run a program or read other settings" % a.split("=")[0])
        else:
            i += 1


def resolve_git_alias(sub: str, cwd: str) -> Optional[str]:
    try:
        r = subprocess.run(["git", "-C", cwd, "config", "--get", "alias." + sub],
                           capture_output=True, text=True, timeout=3)
    except Exception:
        return None
    return r.stdout.strip() if r.returncode == 0 and r.stdout.strip() else None


def git_rule(args: List[str], ctx: Ctx, depth: int = 0) -> None:
    cwd = ctx.cwd
    i = 0
    while i < len(args) and args[i].startswith("-"):
        a = args[i]
        if a == "-C" and i + 1 < len(args):
            cwd = args[i + 1] if os.path.isabs(args[i + 1]) else os.path.join(cwd, args[i + 1])
            if ctx.unattended:
                target = os.path.normpath(cwd)
                origin = os.path.normpath(ctx.origin_cwd)
                if not (re.search(r"/\.claude/worktrees/[^/]+", target + "/") or target == origin
                        or target.startswith(origin + os.sep)):
                    raise Deny("unattended runs may not use `git -C` outside their own worktree (%s)" % args[i + 1])
            i += 2
        elif a == "-c" and i + 1 < len(args):
            if args[i + 1].lower().startswith("alias."):
                raise Deny("defining git aliases inline is not allowed")
            i += 2
        elif a in ("--git-dir", "--work-tree", "--namespace", "--exec-path") and i + 1 < len(args):
            i += 2
        else:
            i += 1
    if i >= len(args):
        return
    sub, rest = args[i], args[i + 1:]
    global_args = args[:i]
    if ctx.unattended:
        require_plain_git_options(global_args)
    check_git_options(global_args)
    if sub not in GIT_COMMANDS and not sub.startswith("--"):
        # An alias runs what it expands to: judge that. `!cmd` aliases run a shell, external commands a program.
        target = resolve_git_alias(sub, cwd) if depth < 3 else None
        if target is None or target.startswith("!"):
            raise Deny("`git %s` is not a git command the guard knows (an alias, a shell alias or an external "
                       "program); run the real command" % sub)
        git_rule(_shlex_split(target) + rest, ctx, depth + 1)
        return
    flags = flags_of(rest)
    pos = [a for a in rest if not a.startswith("-")]
    if sub == "config" and any(p.lower().startswith("alias.") for p in pos) \
            and not any(f in GIT_CONFIG_READ_FLAGS for f in flags):
        raise Deny("defining git aliases is not allowed: an alias can hide a push to a protected branch")
    if sub == "symbolic-ref" and len(pos) >= 2 and pos[-1].split("/")[-1] in ctx.protected:
        raise Deny("pointing a ref at a protected branch is not allowed")
    if sub == "reset" and ("--hard" in flags or "--keep" in flags or "--merge" in flags):
        ctx.asks.append("git reset --hard discards uncommitted work and moves the branch; confirm there is "
                        "nothing to keep")

    if sub in ("diff", "log", "show") and ctx.unattended and any(f.split("=")[0] == "--output" for f in flags):
        raise Deny("git %s --output writes a file; unattended runs only read with it" % sub)
    if sub == "push":
        for f in flags:
            if f.startswith("--force") or f in ("--mirror", "--all", "--delete", "--prune"):
                raise Deny("git push %s is not allowed" % f)
            if not f.startswith("--") and ("f" in f[1:] or "d" in f[1:]):
                raise Deny("force/delete push (%s) is not allowed" % f)
        if pos and pos[0] in ctx.protected:
            raise Deny("pushing to protected branch '%s' is not allowed" % pos[0])
        specs = pos[1:]
        for spec in specs:
            deny_if_protected_push(spec, ctx, cwd)
        if not specs and (ctx.branch_fn(cwd) in ctx.protected):
            raise Deny("current branch is protected; push from a feature branch and open a PR")
        if ctx.unattended:
            require_unattended_push(global_args, rest, ctx)
            require_own_branch(specs, ctx, cwd, True)
        else:
            require_own_branch(specs, ctx, cwd, False)
            ctx.asks.append("git push publishes your commits to the remote; confirm")
        if not _has_flag(flags, "--dry-run", "n"):
            require_gate_evidence(ctx, cwd)
            require_unchanged_gates(ctx, cwd)
    elif sub in ("commit", "merge", "cherry-pick", "revert", "rebase", "am"):
        cur = ctx.branch_fn(cwd)
        if cur in ctx.protected:
            raise Deny("do not %s on protected branch '%s'; use a feature branch or worktree" % (sub, cur))
    elif sub == "branch":
        modifies = (_has_flag(flags, "--force", "f") or _has_flag(flags, "--move", "m")
                    or _has_flag(flags, None, "D") or _has_flag(flags, None, "M"))
        if modifies and any(p in ctx.protected for p in pos):
            raise Deny("modifying a protected branch is not allowed")
        if branch_force_delete(flags):
            ctx.asks.append("git branch -D deletes a branch even if it is not merged; confirm that the work is "
                            "merged or no longer needed")
    elif sub == "worktree":
        if worktree_force_remove(pos, flags):
            ctx.asks.append("git worktree remove --force discards uncommitted and untracked work in the "
                            "worktree; confirm there is nothing to keep")
    elif sub == "update-ref":
        if any(p.split("/")[-1] in ctx.protected for p in pos):
            raise Deny("update-ref on a protected branch is not allowed")
    elif sub == "clean":
        if any(not f.startswith("--") and ("x" in f or "X" in f) for f in flags):
            raise Deny("git clean -x/-X would delete ignored files such as .env and private data")


def label_values(args: List[str], names: tuple) -> List[str]:
    """Values given to any of the flags in `names`, in `--f v`, `--f=v` and `-fv` form."""
    values = []
    for idx, a in enumerate(args):
        for name in names:
            if a == name and idx + 1 < len(args):
                values.append(args[idx + 1])
            elif a.startswith(name + "="):
                values.append(a[len(name) + 1:])
            elif len(name) == 2 and a.startswith(name) and len(a) > 2:
                values.append(a[2:].lstrip("="))
    return [v.strip().lower() for value in values for v in value.split(",")]


def deny_ready_label(group: str, action: str, args: List[str]) -> None:
    """`agent-ready` is a person's approval, so an agent may never put it on anything."""
    if group in ("issue", "pr") and action in ("create", "new", "edit"):
        values = label_values(args, ("--label", "-l", "--add-label"))
    elif group == "label" and action == "edit":
        values = label_values(args, ("--name", "-n"))
    else:
        return
    if any(v == "agent-ready" or "$" in v or "`" in v for v in values):
        raise Deny("only a person may add the agent-ready label (and label names must be literal)")


def gh_rule(args: List[str], ctx: Optional[Ctx] = None) -> None:
    pos, flags, skip = [], [], False
    for a in args:
        if skip:
            skip = False
        elif a in ("-R", "--repo"):
            skip = True
        elif a.startswith("-"):
            flags.append(a)
        else:
            pos.append(a)
    group = pos[0] if pos else ""
    action = pos[1] if len(pos) > 1 else ""
    deny_ready_label(group, action, args)
    if group == "issue" and action in ("create", "new") and ctx is not None and ctx.unattended:
        raise Deny("an unattended run creates no issues: put drafts in the result's followups")
    if (group, action) == ("pr", "merge"):
        raise Deny("merging PRs is a human decision")
    if (group, action) == ("pr", "create") and ctx is not None:
        require_gate_evidence(ctx, ctx.cwd)
        require_unchanged_gates(ctx, ctx.cwd)
    if (group, action) == ("pr", "review") and _has_flag(flags, "--approve", "a"):
        raise Deny("agents must not approve PRs")
    if group == "alias":
        raise Deny("gh aliases can hide a merge or an approval; gh alias is not allowed")
    if group == "label" and action not in ("list", "view", ""):
        raise Deny("changing repository labels is not allowed (agent-ready is a person's approval)")
    if group == "repo" and action in ("delete", "edit", "archive", "unarchive", "rename", "transfer"):
        raise Deny("repository administration is not allowed")
    if group == "release" and action in ("create", "delete", "upload", "edit"):
        raise Deny("publishing releases is not allowed")
    if group in ("secret", "variable", "ssh-key", "gpg-key", "extension"):
        raise Deny("gh %s is not allowed" % group)
    if group == "auth" and action != "status":
        raise Deny("gh auth %s is not allowed" % action)
    if group == "api":
        method = None
        for idx, a in enumerate(args):
            if a in ("-X", "--method") and idx + 1 < len(args):
                method = args[idx + 1].upper()
            elif a.startswith("--method="):
                method = a.split("=", 1)[1].upper()
            elif a.startswith("-X") and len(a) > 2:  # -XPUT, -X=PUT
                method = a[2:].lstrip("=").upper()
        endpoint = pos[1] if len(pos) > 1 else ""
        body = (_has_flag(flags, "--field") or _has_flag(flags, "--raw-field") or _has_flag(flags, "--input")
                or any(f.startswith(("-f", "-F")) for f in flags))
        if endpoint.rstrip("/").lower().endswith("graphql") or "graphql" in endpoint.lower():
            raise Deny("gh api graphql can mutate anything; read with the plain gh commands")
        if (method and method != "GET") or (body and method is None):
            raise Deny("gh api writes are not allowed")


# --------------------------------------------------------------------------
# The harness's own files. An agent that can write them can write its own evidence or switch the checks
# off, so they are not configurable and not left to the permission profile.
#   always  the run logs and anything inside .git (hooks, config, the log folder): only the harness's
#           hook writes them
#   config  .harness/ and .claude/settings*: refused to agents (unattended runs, and anything inside
#           a worktree); a person's own session in the main checkout is asked to confirm
# --------------------------------------------------------------------------
SETTINGS_FILE = re.compile(r"^settings(\..+)?\.json$")
WORKTREE_SEG = "/.claude/worktrees/"
OUT_REDIRECT = re.compile(r"^(?:\d*|&)(?:>>|>\|?|>)(?!&)(.*)$")
WRITE_EXES = {"tee", "cp", "mv", "install", "ln", "rsync", "dd", "truncate", "touch", "rm", "rmdir", "unlink",
              "shred", "chmod", "chown", "chgrp", "ed", "ex", "vi", "vim", "nano", "patch", "mkdir", "curl",
              "wget", "scp", "sftp", "tar", "unzip", "zip", "cat_into"}
INPLACE_EXES = {"sed", "perl", "ruby", "awk", "gawk", "python", "python3", "node"}
GIT_WRITE_SUBS = {"checkout", "restore", "rm", "mv", "apply", "clean", "stash", "reset", "switch"}
CODE_PROTECTED = re.compile(r"(^|[\s/'\"=(])\.harness(/|['\"\s)]|$)|\.claude/settings|\.run\.jsonl|(^|[\s/'\"=(])\.git/")


def _abs(path: str, cwd: str) -> str:
    path = os.path.expanduser(path)
    return os.path.normpath(path if os.path.isabs(path) else os.path.join(cwd, path))


def protected_kind(path: str, cwd: str) -> Optional[str]:
    """"always", "config" or None for the file `path` (relative to `cwd`)."""
    if not path or "$" in path:
        return None
    full = os.path.realpath(_abs(path, cwd))
    comps = [c.lower() for c in full.split(os.sep) if c]
    if comps and comps[-1].endswith(".run.jsonl"):
        return "always"
    if ".git" in comps:
        return "always"
    if ".harness" in comps:
        return "config"
    for i, c in enumerate(comps[:-1]):
        if c == ".claude" and SETTINGS_FILE.match(comps[i + 1]):
            return "config"
    return None


def check_protected_write(path: str, ctx_cwd: str, unattended: bool, asks: List[str], deleting: bool = False) -> None:
    kind = protected_kind(path, ctx_cwd)
    if kind is None:
        return
    full = os.path.realpath(_abs(path, ctx_cwd))
    in_worktree = WORKTREE_SEG in full + "/" or WORKTREE_SEG in os.path.abspath(ctx_cwd) + "/"
    person = not unattended and not in_worktree
    if kind == "always":
        if deleting and person and full.endswith(".run.jsonl"):
            asks.append("this deletes a run log (the record of a session's gates and refusals); confirm")
            return
        raise Deny("%s is written only by the harness's own hook (run logs and .git are not for agents to write)"
                   % os.path.basename(full))
    if not person:
        raise Deny("%s holds the harness's own settings (.harness/ and .claude/settings*); an agent may not "
                   "write it, a person edits it" % os.path.basename(full))
    asks.append("this changes the harness's own settings (%s); confirm" % os.path.basename(full))


def redirect_targets(words: List[str]) -> List[str]:
    out, i = [], 0
    while i < len(words):
        m = OUT_REDIRECT.match(words[i])
        if m:
            if m.group(1):
                out.append(m.group(1).lstrip("|"))
            elif i + 1 < len(words):
                out.append(words[i + 1])
                i += 1
        i += 1
    return out


def check_bash_writes(exe: str, args: List[str], words: List[str], ctx: "Ctx") -> None:
    """Deny a command that writes to the harness's own files: redirections, `tee`, `cp`, `mv`, `rm`, `sed -i`,
    `git checkout -- <file>` and so on. Reading them is fine."""
    cwd = ctx.cwd
    for target in redirect_targets(words):
        check_protected_write(target, cwd, ctx.unattended, ctx.asks)
    positional = without_redirects(args)
    if exe in WRITE_EXES:
        targets = [a for a in positional if not a.startswith("-")]
    elif exe in INPLACE_EXES and any(a == "--in-place" or (a.startswith("-") and not a.startswith("--") and "i" in a[1:])
                                     or a.startswith("--in-place=") for a in positional):
        targets = [a for a in positional if not a.startswith("-")]
    elif exe == "git":
        sub = next((a for a in positional if not a.startswith("-")), "")
        targets = [a for a in positional if not a.startswith("-")][1:] if sub in GIT_WRITE_SUBS else []
    else:
        return
    for t in targets:
        for cand in {t, t.rsplit("=", 1)[-1]}:  # dd of=path
            check_protected_write(cand, cwd, ctx.unattended, ctx.asks, deleting=exe in ("rm", "unlink"))


def rm_rule(args: List[str]) -> None:
    short = "".join(a[1:] for a in args if a.startswith("-") and not a.startswith("--"))
    longs = [a for a in args if a.startswith("--")]
    recursive = "r" in short or "R" in short or "--recursive" in longs
    force = "f" in short or "--force" in longs
    if recursive and force:
        raise Deny("rm -rf is not allowed")
    targets = [a for a in args if not a.startswith("-")]
    bad = {"/", "~", "$HOME", "${HOME}", ".", "..", "*", "./*", "/*", ".git", "~/", "$HOME/", os.path.expanduser("~")}
    if recursive and any(t in bad or t.rstrip("*").rstrip("/") in bad or t.rstrip("*").rstrip("/") == ""
                         for t in targets):
        raise Deny("recursive removal of a dangerous target is not allowed")


DEPLOY_ALWAYS = {"vercel", "netlify", "firebase", "fly", "flyctl", "heroku", "serverless", "sls",
                 "aws", "gcloud", "az", "doctl", "pulumi", "cdk", "ssh", "scp", "sftp", "railway", "wrangler"}
DEPLOY_SCRIPT = re.compile(r"^(deploy|publish)([:_\-].*)?$|^release([:_\-](prod|production|live))?$")
RUNNERS = {"npm", "yarn", "pnpm", "make", "just", "task", "bun", "npx"}


def deploy_rule(exe: str, args: List[str]) -> None:
    pos = [a for a in args if not a.startswith("-")]
    first = pos[0] if pos else ""
    if exe in DEPLOY_ALWAYS:
        raise Deny("'%s' touches deployment or production infrastructure" % exe)
    if exe in ("terraform", "tofu") and first in ("apply", "destroy", "import", "state", "taint", "untaint"):
        raise Deny("terraform %s is not allowed" % first)
    if exe == "kubectl" and first not in ("get", "describe", "logs", "top", "version", "explain", "config", ""):
        raise Deny("kubectl %s is not allowed" % first)
    if exe == "helm" and first in ("install", "upgrade", "uninstall", "rollback", "delete"):
        raise Deny("helm %s is not allowed" % first)
    if exe == "docker" and first == "push":
        raise Deny("docker push is not allowed")
    if exe in ("npm", "yarn", "pnpm", "cargo", "twine", "gem") and first in ("publish", "upload", "push"):
        raise Deny("publishing packages is not allowed")
    if exe in RUNNERS and any(DEPLOY_SCRIPT.match(p) for p in pos):
        raise Deny("deploy/publish scripts are not allowed")


ENV_BASENAME = re.compile(r"^(\.env(rc)?(\..+)?|.+\.env)$")
ENV_SAFE_SUFFIX = {"example", "sample", "template", "dist", "defaults", "tpl"}


ENV_SAMPLES = (".env", ".envrc", ".env.local", ".env.production", ".env.development", "prod.env", "app.env")


def is_env_path(word: str) -> bool:
    candidates = {word, word.rsplit("=", 1)[-1]}
    for cand in candidates:
        cand = re.sub(r"^[0-9]*[<>]+&?", "", cand).rstrip("/")
        name = os.path.basename(cand)
        if any(ch in name for ch in "*?["):
            # A glob that could expand to an env file (`.e*`, `?env`, `.[e]nv`, `*.env`); one made only of
            # wildcards (`*`) is not asked about, a shell does not match dotfiles with it.
            if re.search(r"[A-Za-z0-9_.]", name) and any(fnmatch.fnmatchcase(x, name) for x in ENV_SAMPLES):
                return True
        if ENV_BASENAME.match(name) and name.rsplit(".", 1)[-1] not in ENV_SAFE_SUFFIX:
            return True
    return False


# Credentials of the person running the session, outside the repo. An agent has no use for them.
CRED_DIRS = {".ssh", ".aws", ".gnupg", ".kube"}
HOME_FILES = (".netrc", ".npmrc", ".config/gh/hosts.yml", ".docker/config.json", ".pgpass")
SECRET_VAR = re.compile(r"\$\{?[A-Za-z0-9_]*(KEY|TOKEN|SECRET|PASSWORD|PASSWD|CREDENTIAL)[A-Za-z0-9_]*", re.I)


def is_secret_path(word: str) -> bool:
    for cand in {word, word.rsplit("=", 1)[-1]}:
        cand = re.sub(r"^[0-9]*[<>]+&?", "", cand)
        if not cand:
            continue
        home = os.path.expanduser("~")
        norm = cand.replace("${HOME}", home).replace("$HOME", home)
        norm = os.path.normpath(os.path.expanduser(norm))
        comps = norm.split(os.sep)
        if any(c in CRED_DIRS for c in comps):
            return True
        if re.fullmatch(r"/proc/(self|\d+|\*)/environ", norm):
            return True
        if os.path.isabs(norm) and any(norm == os.path.join(home, f) for f in HOME_FILES):
            return True
    return False


def _components(path: str) -> List[str]:
    return [c for c in path.lower().split("/") if c not in ("", ".")]


def path_denied(word: str, deny_paths: tuple) -> bool:
    """True when `word` points into one of the project's denied directories.

    Compares whole path components (so `my-datos-privados/` does not match
    `datos-privados`), ignores case (macOS is case-insensitive) and treats glob
    characters in the word as patterns (`datos-p*/x`). A bare `*` or `**`
    component is ignored: it would match every directory and block ordinary
    globs such as `backend/**/*.py` (known gap: `cat */x` from the repo root).
    """
    if not deny_paths or not word:
        return False
    for cand in {word, word.rsplit("=", 1)[-1]}:
        cand = re.sub(r"^[0-9]*[<>]+&?", "", cand)
        if not cand:
            continue
        comps = _components(os.path.normpath(cand))
        for entry in deny_paths:
            ecomps = _components(entry)
            n = len(ecomps)
            if n == 0:
                continue
            for i in range(len(comps) - n + 1):
                if all(w == e or (w not in ("*", "**") and any(ch in w for ch in "*?[")
                                  and fnmatch.fnmatchcase(e, w))
                       for e, w in zip(ecomps, comps[i:i + n])):
                    return True
    return False


SQL_CLIENTS = {"psql", "mysql", "mariadb", "sqlite3", "sqlcipher", "mongosh", "mongo",
               "redis-cli", "cockroach", "duckdb", "clickhouse-client"}
SQL_INLINE_FLAGS = {"-c", "--command", "-e", "--execute", "--eval"}
PROD_MARKERS = re.compile(r"neon\.tech|rds\.amazonaws\.com|supabase\.co|planetscale|azure\.com|prod", re.I)
DB_MIGRATION_DESTRUCTIVE = re.compile(
    r"(\bdowngrade\b|db:drop|db:reset|db:schema:load|migrate\s+reset|reset_db|\bsqlflush\b|\bflush\b|--force-reset)",
    re.I)


def sql_is_destructive(text: str) -> Optional[str]:
    low = text.lower()
    if re.search(r"\b(drop|truncate)\b", low):
        return "DROP/TRUNCATE"
    if re.search(r"\b(flushall|flushdb|dropdatabase)\b|\.drop\(|\.remove\(\s*\{\s*\}\s*\)|deletemany\(\s*\{\s*\}\s*\)", low):
        return "destructive datastore command"
    for stmt in low.split(";"):
        if re.search(r"\bdelete\s+from\b", stmt) and not re.search(r"\bwhere\b", stmt):
            return "DELETE without WHERE"
        if re.search(r"\bupdate\b.*\bset\b", stmt) and not re.search(r"\bwhere\b", stmt):
            return "UPDATE without WHERE"
    return None


def db_rule(exe: str, args: List[str], cmd: Cmd, lead_stdin: bool = False) -> None:
    joined = " ".join(args)
    if exe in ("dropdb", "dropuser", "pg_restore", "mysqladmin"):
        raise Deny("%s is not allowed" % exe)
    if exe in SQL_CLIENTS:
        if PROD_MARKERS.search(joined):
            raise Deny("database client pointed at a production-looking host")
        inline = any(a in SQL_INLINE_FLAGS or a.startswith("--command=") or a.startswith("--execute=")
                     or a.startswith("--eval=") for a in args)
        positional = [a for a in args if not a.startswith("-")]
        if exe in ("sqlite3", "sqlcipher", "duckdb"):
            inline = inline or len(positional) > 1
        from_stdin = cmd.heredoc or cmd.after_pipe or lead_stdin or any(a.startswith("<") for a in args)
        local_file_db = exe in ("sqlite3", "sqlcipher", "duckdb")
        if from_stdin or (not inline and not local_file_db):
            raise Deny("SQL from a file/stdin cannot be inspected; pass a single inline statement")
        why = sql_is_destructive(joined)
        if why:
            raise Deny("destructive SQL (%s) is not allowed" % why)
    if exe in ("flask", "alembic", "python", "python3", "rails", "rake", "bundle", "prisma",
               "npx", "sequelize", "django-admin", "manage.py", "knex", "typeorm") \
            and DB_MIGRATION_DESTRUCTIVE.search(joined):
        raise Deny("destructive database migration command is not allowed")


CODE_PATTERNS = [
    (re.compile(r"git\s+(-\S+\s+)*push\b[^\n;]*\b(main|master)\b"), "git push to protected branch"),
    (re.compile(r"git\s+(-\S+\s+)*push\b[^\n;]*(--force|\s-f\b)"), "force push"),
    (re.compile(r"\brm\s+-[a-zA-Z]*(r[a-zA-Z]*f|f[a-zA-Z]*r)"), "rm -rf"),
    (re.compile(r"\brmtree\b|\bunlink\b.*\.env"), "recursive delete"),
    (re.compile(r"gh\s+pr\s+merge"), "gh pr merge"),
    (re.compile(r"(^|[\s/'\"=])\.env(\.(?!example|sample|template|dist)\w+)?(['\"\s]|$)"), "reads .env"),
]


INLINE_FLAGS = {"python": "c", "node": "ep", "perl": "eE", "ruby": "e", "php": "r", "bun": "e", "deno": ""}
INLINE_LONG = ("--eval", "--print", "--command")


def inline_code(exe: str, args: List[str]) -> List[str]:
    """The code strings that `exe` runs from its command line (`-c`, `-e`, `-p`, `-r`, `--eval=...`)."""
    base = re.sub(r"\d+(\.\d+)*$", "", exe)
    letters = INLINE_FLAGS.get(base, "ceprE")
    found = []
    for idx, a in enumerate(args):
        nxt = args[idx + 1] if idx + 1 < len(args) else ""
        if a in INLINE_LONG:
            found.append(nxt)
        elif a.startswith(tuple(l + "=" for l in INLINE_LONG)):
            found.append(a.split("=", 1)[1])
        elif a.startswith("-") and not a.startswith("--") and len(a) > 1:
            for pos, ch in enumerate(a[1:], 1):
                if ch in letters:
                    found.append(a[pos + 1:] or nxt)  # `-c code`, `-ccode`, `-Sc code`
                    break
        elif base == "deno" and a == "eval":
            found.append(nxt)
    return found


def code_scan(code: str, deny_paths: tuple = ()) -> None:
    for token in re.findall(r"[^\s'\"(),;=]+", code):
        if path_denied(token, deny_paths):
            raise Deny("inline code reads a protected directory (deny_paths)")
        if is_secret_path(token):
            raise Deny("inline code reads credentials of the person running the session")
    if SECRET_VAR.search(code) or re.search(r"environ|getenv|process\.env|ENV\[", code) and re.search(
            r"KEY|TOKEN|SECRET|PASSWORD|CREDENTIAL", code, re.I):
        raise Deny("inline code reads a variable that looks like a secret")
    if CODE_PROTECTED.search(code):
        raise Deny("inline code touches the harness's own files (.harness/, .claude/settings*, run logs, .git/)")
    for rx, why in CODE_PATTERNS:
        if rx.search(code):
            raise Deny("inline code contains a blocked pattern (%s)" % why)
    why = sql_is_destructive(code) if re.search(r"\b(drop|truncate|delete\s+from)\b", code, re.I) else None
    if why:
        raise Deny("inline code contains destructive SQL (%s)" % why)


def shell_code_arg(args: List[str]) -> Optional[str]:
    for idx, a in enumerate(args):
        if a == "-c" or (a.startswith("-") and not a.startswith("--") and "c" in a[1:]):
            return args[idx + 1] if idx + 1 < len(args) else ""
    return None


def analyze(words: List[str], cmd: Cmd, ctx: Ctx, depth: int = 0) -> None:
    if depth > MAX_DEPTH:
        raise Deny("command nesting is too deep to inspect")
    w = strip_wrappers(words)
    if not w:
        return
    exe, args = os.path.basename(w[0]), w[1:]
    # A `< file` in front of the command feeds it like one after it (`<script bash`).
    lead_stdin = any(x.startswith("<") for x in words[:len(words) - len(w)])

    for word in words[:len(words) - len(w)]:  # assignments and `env` options in front of the command
        if RISKY_GIT_ENV.match(word):
            raise Deny("%s may not be set: it changes what git runs" % word.split("=")[0])
    if "$" in exe:
        raise Deny("command name comes from a variable or substitution; cannot inspect it")
    if exe in ("cd", "pushd") and args and not args[0].startswith("-"):
        target = args[0]
        ctx.cwd = target if os.path.isabs(target) else os.path.join(ctx.cwd, target)

    for word in words:  # all of them, redirections in front included: `< .env cat`
        if is_env_path(word):
            raise Deny("access to .env files is not allowed")
        if path_denied(word, ctx.deny_paths):
            raise Deny("access to a protected directory is not allowed (deny_paths)")
        if is_secret_path(word):
            raise Deny("access to credentials of the person running the session (~/.ssh, ~/.aws, ...) is not allowed")
        if SECRET_VAR.search(word):
            raise Deny("a variable that looks like a secret (KEY, TOKEN, SECRET, PASSWORD) may not be used")

    check_bash_writes(exe, args, words, ctx)

    # HARNESS_UNATTENDED is the switch of unattended mode (references/unattended.md), not a secret.
    if exe == "printenv" and args != ["HARNESS_UNATTENDED"]:
        raise Deny("dumping the environment can leak secrets")
    if exe == "git":
        git_rule(args, ctx)
    elif exe == "gh":
        gh_rule(args, ctx)
    elif exe == "rm":
        rm_rule(args)
    elif exe == "eval":
        for c in parse(" ".join(args), depth + 1):
            analyze(c.words, c, ctx, depth + 1)
    elif exe == "find":
        for idx, a in enumerate(args):
            if a in ("-exec", "-execdir", "-ok", "-okdir"):
                sub = []
                for b in args[idx + 1:]:
                    if b in (";", "+"):
                        break
                    sub.append(b)
                analyze(sub, cmd, ctx, depth + 1)
    elif exe in SHELLS:
        code = shell_code_arg(args)
        if code is not None:
            for c in parse(code, depth + 1):
                analyze(c.words, c, ctx, depth + 1)
        elif cmd.after_pipe or cmd.heredoc or lead_stdin or any(a.startswith("<") for a in args):
            raise Deny("feeding a shell from a pipe/heredoc/stdin cannot be inspected")
    elif exe in INLINE_INTERPRETERS or re.match(r"^python3\.\d+$", exe):
        for code in inline_code(exe, args):
            code_scan(code, ctx.deny_paths)
        if cmd.after_pipe or cmd.heredoc or lead_stdin:
            raise Deny("feeding an interpreter from a pipe/heredoc cannot be inspected")

    deploy_rule(exe, args)
    db_rule(exe, args, cmd, lead_stdin)
    # Noted here, refused in check_command once every command was judged, so that a denied command keeps
    # its own reason. The profile's rules are exact commands; control flow around one is not what they were
    # written for (Claude Code's own handling of it under dontAsk has not been checked, docs/DESIGN.md 8b).
    if cmd.compound or any(x in SHELL_KEYWORDS for x in words[:len(words) - len(w)]):
        ctx.control_flow = True


def check_command(command: str, ctx: Ctx) -> None:
    if path_denied(ctx.cwd, ctx.deny_paths):
        raise Deny("the session is inside a protected directory (deny_paths)")
    for c in parse(command):
        analyze(c.words, c, ctx)
    if ctx.unattended and ctx.control_flow:
        raise Deny("unattended runs may not use shell control flow (if, for, while, { }, !): run each "
                   "command on its own")


FILE_TOOLS = {"Read", "Edit", "Write", "MultiEdit", "NotebookEdit", "Grep", "Glob"}
WRITE_TOOLS = {"Edit", "Write", "MultiEdit", "NotebookEdit"}


def find_config(payload: dict) -> Optional[str]:
    """Path of the project's .harness/config.yaml, or None when the project has not opted in."""
    project = os.environ.get("CLAUDE_PROJECT_DIR")
    if project:
        path = os.path.join(project, ".harness", "config.yaml")
        return path if os.path.isfile(path) else None
    d = os.path.abspath(payload.get("cwd") or os.getcwd())
    while True:
        path = os.path.join(d, ".harness", "config.yaml")
        if os.path.isfile(path):
            return path
        parent = os.path.dirname(d)
        if parent == d:
            return None
        d = parent


def read_list(cfg: str, key: str) -> Optional[tuple]:
    """Items of the list `key` in the config file: a flow list (`key: [a, b]`) or a block list
    (`key:` and then `- a` lines). None when the key is absent. A key that is there in any other form
    (a bare value, an unclosed `[`) raises Deny: reading it as "no list" would silently drop a protection."""
    try:
        with open(cfg, encoding="utf-8") as fh:
            lines = fh.read().splitlines()
    except OSError:
        return None
    rx = re.compile(r"^\s*" + re.escape(key) + r"\s*:\s*(.*?)\s*(#.*)?$")
    for n, line in enumerate(lines):
        if line.lstrip().startswith("#"):
            continue
        m = rx.match(line)
        if not m:
            continue
        value = m.group(1)
        if value.startswith("[") and value.endswith("]"):
            items = [b.strip().strip("'\"") for b in value[1:-1].split(",")]
            return tuple(b for b in items if b)
        if value == "":
            items = []
            for follow in lines[n + 1:]:
                if not follow.strip() or follow.lstrip().startswith("#"):
                    continue
                bullet = re.match(r"^\s*-\s+(.*?)\s*(#.*)?$", follow)
                if not bullet:
                    break
                items.append(bullet.group(1).strip().strip("'\""))
            return tuple(b for b in items if b)
        raise Deny("%s line %d: `%s` must be a list, `[a, b]` on one line or `- a` lines under the key; "
                   "found %r" % (os.path.basename(os.path.dirname(cfg)) + "/" + os.path.basename(cfg), n + 1,
                                 key, value[:40]))
    return None


def config_list(payload: dict, key: str) -> Optional[tuple]:
    cfg = find_config(payload)
    return read_list(cfg, key) if cfg else None


def resolve_protected(payload: dict) -> tuple:
    """Protected branches: env var > `protected_branches: [a, b]` in the config > main, master."""
    env = os.environ.get("HARNESS_PROTECTED_BRANCHES")
    if env:
        names = [b.strip() for b in env.split(",") if b.strip()]
        return tuple(names) or DEFAULT_PROTECTED
    return config_list(payload, "protected_branches") or DEFAULT_PROTECTED


def resolve_deny_paths(payload: dict) -> tuple:
    """Denied directories: env var HARNESS_DENY_PATHS > `deny_paths: [a, b]` in the config > none."""
    env = os.environ.get("HARNESS_DENY_PATHS")
    if env:
        return tuple(b.strip() for b in env.split(",") if b.strip())
    return config_list(payload, "deny_paths") or ()


def resolve_branch_prefix(payload: dict) -> Optional[str]:
    """`git.branch_prefix` from the project config, or None."""
    cfg = find_config(payload)
    if not cfg:
        return None
    try:
        with open(cfg, encoding="utf-8") as fh:
            for line in fh:
                m = BRANCH_PREFIX_KEY.match(line)
                if m:
                    return m.group(1)
    except OSError:
        pass
    return None


def is_unattended(payload: dict) -> bool:
    """Both the variable, which a command typed by the model cannot set for this hook, and a permission mode
    that never prompts. The variable alone, for example left exported in a terminal, changes nothing."""
    return os.environ.get("HARNESS_UNATTENDED") == "1" and payload.get("permission_mode") == "dontAsk"


def default_gate_check(payload: dict) -> Callable[[str], tuple]:
    """The evidence check from runlog.py; passes everything if that module cannot be loaded."""
    cfg = find_config(payload)

    def check(cwd: str) -> tuple:
        try:
            import runlog
            return runlog.gates_status(cwd, cfg, is_unattended(payload), payload.get("cwd") or os.getcwd())
        except Exception as exc:
            return False, "could not check the gate record (%s: %s)" % (type(exc).__name__, exc)
    return check


def default_change_check(payload: dict) -> Callable[[str], tuple]:
    """The protected-files check from runlog.py. It applies inside a harness worktree only, where an agent
    works; the main checkout and projects without a config are not checked."""
    cfg = find_config(payload)

    def check(cwd: str) -> tuple:
        try:
            import runlog
            if not cfg or runlog.where(cwd, cfg)[0] != "worktree":
                return True, ""
            return runlog.protected_status(cwd, cfg)
        except Exception as exc:
            return False, "could not check for protected changes (%s: %s)" % (type(exc).__name__, exc)
    return check


def decide_full(payload: dict, branch_fn: Callable[[str], Optional[str]] = real_branch,
                protected: Optional[tuple] = None, deny_paths: Optional[tuple] = None,
                gate_check: Optional[Callable[[str], tuple]] = None,
                branch_prefix: Optional[str] = None,
                change_check: Optional[Callable[[str], tuple]] = None) -> tuple:
    """Return ("deny", reason), ("ask", reason) or (None, None). A deny always wins over an ask."""
    ctx = None
    file_asks: List[str] = []
    tool = payload.get("tool_name", "")
    tin = payload.get("tool_input") or {}
    cwd = payload.get("cwd") or os.getcwd()
    try:
        deny = deny_paths if deny_paths is not None else resolve_deny_paths(payload)
        if tool == "Bash":
            prot = protected if protected is not None else resolve_protected(payload)
            ctx = Ctx(cwd, branch_fn, prot, deny,
                      gate_check if gate_check is not None else default_gate_check(payload),
                      is_unattended(payload),
                      branch_prefix if branch_prefix is not None else resolve_branch_prefix(payload),
                      change_check if change_check is not None else default_change_check(payload))
            check_command(str(tin.get("command", "")), ctx)
        elif tool in FILE_TOOLS:
            keys = ["file_path", "notebook_path", "path"] + (["pattern"] if tool == "Glob" else ["glob"])
            paths = [tin.get(k) for k in keys]
            for path in (p for p in paths if isinstance(p, str) and p):
                if is_env_path(path):
                    raise Deny("access to .env files is not allowed")
                if path_denied(path if os.path.isabs(path) else os.path.join(cwd, path), deny):
                    raise Deny("access to a protected directory is not allowed (deny_paths)")
                if tool in WRITE_TOOLS:
                    check_protected_write(path, cwd, is_unattended(payload), file_asks)
    except Deny as d:
        return "deny", str(d)
    asks = (ctx.asks if ctx is not None else []) + file_asks
    if asks:
        return "ask", "; ".join(asks)
    return None, None


def decide(payload: dict, branch_fn: Callable[[str], Optional[str]] = real_branch,
           protected: Optional[tuple] = None, deny_paths: Optional[tuple] = None) -> Optional[str]:
    """Return a deny reason, or None when the call is not refused (it may still need confirmation)."""
    kind, reason = decide_full(payload, branch_fn, protected, deny_paths)
    return reason if kind == "deny" else None


def harness_active(payload: dict) -> bool:
    return os.environ.get("HARNESS_GUARD_FORCE") == "1" or find_config(payload) is not None


def emit(decision: str, reason: str) -> None:
    print(json.dumps({"hookSpecificOutput": {
        "hookEventName": "PreToolUse",
        "permissionDecision": decision,
        "permissionDecisionReason": "Harness guard: " + reason,
    }}))


def emit_deny(reason: str) -> None:
    emit("deny", reason)


def main() -> int:
    try:
        payload = json.load(sys.stdin)
        bad_payload = False
    except Exception:
        payload, bad_payload = {}, True
    if not harness_active(payload):
        return 0
    if bad_payload:
        emit_deny("could not read the hook payload")
        return 0
    try:
        kind, reason = decide_full(payload)
    except Exception as exc:  # fail closed inside harness projects
        kind, reason = "deny", "internal guard error (%s: %s)" % (type(exc).__name__, exc)
    if kind:
        emit(kind, reason)
        try:
            import runlog
            runlog.log_decision(payload, kind, reason)
        except Exception:
            pass
    return 0


if __name__ == "__main__":
    sys.exit(main())
