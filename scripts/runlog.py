#!/usr/bin/env python3
"""Execution log and gate evidence for the TPO harness (stdlib only, Python 3.9+).

Two jobs:

1. Hook (PostToolUse and PostToolUseFailure, Bash only): append one JSON line to a
   git-ignored run log for each gate command, `git commit`, `git push` and
   `gh pr create` that ran, with its exit code. The harness writes the log, not the
   model. The guard also appends the commands it denied or asked about.
2. Evidence: `gates_status()` tells the guard whether every configured gate passed,
   on exactly the files the checkout has now, before a `git push` or `gh pr create`.

Where the log lives: `<project root>/.git/harness/<slug>.run.jsonl` for a session
inside the worktree `<slug>`, and `<project root>/.git/harness/_main.run.jsonl` otherwise
(`.claude/harness-logs/` when `.git` is not a directory). It is outside every worktree and
outside the folders an agent may write to, and the guard denies writes to it.

A gate counts only when the Bash call is exactly the configured command (one simple
command, no `||`, `;`, `|`, `$(`...) or the canonical wrapper that echoes its exit code, and
the record carries a fingerprint of the files at that moment, so any later change makes it
stale. It records no command output.

CLI: `python3 runlog.py summary <log file>` prints a readable table.
     `python3 runlog.py verify <slug>` checks `<slug>.result.json` against the run log (exit 0
     the claims match, 1 a gate claimed as passed is not shown passing, 2 a file is missing).
"""
from __future__ import annotations

import hashlib
import json
import os
import re
import shlex
import stat
import subprocess
import sys
import time
from typing import Dict, List, Optional, Tuple

HERE = os.path.dirname(os.path.abspath(__file__))
if HERE not in sys.path:
    sys.path.insert(0, HERE)
import guard  # noqa: E402

WORKTREES = os.sep + ".claude" + os.sep + "worktrees" + os.sep
MAX_BYTES = 2 * 1024 * 1024        # past this, refusals are no longer logged
HARD_MAX_BYTES = 8 * 1024 * 1024   # past this, gates cannot be recorded: pushes are refused
MAX_COMMAND = 240
GIT_GLOBAL_WITH_VALUE = ("-C", "-c", "--git-dir", "--work-tree", "--namespace", "--exec-path")
ECHOED_EXIT = re.compile(r"^exit (\d{1,3})$")
# The one form in which an echoed exit code is believed (the skills' template).
WRAPPED_GATE = re.compile(r'^out=\$\((?P<gate>.+) 2>&1\); code=\$\?; echo "\$out" \| tail -n \d{1,3}; echo "exit \$code"$')


# --------------------------------------------------------------------------
# Config (one-line `key: value` and the `gates:` block; no YAML library)
# --------------------------------------------------------------------------
def _lines(cfg: str) -> List[str]:
    try:
        with open(cfg, encoding="utf-8") as fh:
            return fh.read().splitlines()
    except OSError:
        return []


def _clean(value: str) -> str:
    value = re.sub(r"\s+#.*$", "", value).strip()
    if len(value) >= 2 and value[0] == value[-1] and value[0] in "'\"":
        value = value[1:-1]
    return value.strip()


def config_value(cfg: str, key: str) -> Optional[str]:
    rx = re.compile(r"^\s*" + re.escape(key) + r"\s*:\s*(.+?)\s*$")
    for line in _lines(cfg):
        if line.lstrip().startswith("#"):
            continue
        m = rx.match(line)
        if m:
            return _clean(m.group(1))
    return None


def config_gates(cfg: str) -> Dict[str, str]:
    """The commands in the `gates:` block, by name (test, lint, build, typecheck...)."""
    gates: Dict[str, str] = {}
    inside = False
    for line in _lines(cfg):
        if not line.strip() or line.lstrip().startswith("#"):
            continue
        if not inside:
            inside = re.match(r"^gates\s*:\s*$", line) is not None
            continue
        if not line[0].isspace():
            break
        m = re.match(r"^\s+([A-Za-z0-9_-]+)\s*:\s*(.+?)\s*$", line)
        if m:
            cmd = _clean(m.group(2))
            if cmd:
                gates[m.group(1)] = cmd
    return gates


def gates_switched_off(unattended: bool) -> bool:
    """HARNESS_REQUIRE_GATES=false in the environment of Claude Code switches the gate check off for a
    person's own session. It is not read from the repository (an agent can edit that) and never applies
    to an unattended run."""
    if unattended:
        return False
    return os.environ.get("HARNESS_REQUIRE_GATES", "").strip().lower() in ("false", "no", "off", "0")


# --------------------------------------------------------------------------
# Where things live
# --------------------------------------------------------------------------
def where(cwd: Optional[str], cfg: Optional[str] = None) -> Tuple[str, Optional[str], Optional[str]]:
    """(kind, project root, log slug) for a directory, by the git checkout that holds it, not by its name.

    kind is "worktree" (a checkout under `<root>/.claude/worktrees/<slug>`), "main" (the project's own
    checkout, which also holds `.claude/` and the folders inside it) or "elsewhere" (any other repository, or
    not a repository). `cd ../..` and `git -C ../..` therefore change the kind, as they change the checkout."""
    real = os.path.realpath(os.path.abspath(cwd or os.getcwd()))
    i = real.find(WORKTREES)
    root = real[:i] if i >= 0 else None
    if root is None and cfg:
        cfg_real = os.path.realpath(cfg)
        j = cfg_real.find(WORKTREES)  # a config found inside a worktree belongs to the main checkout's project
        root = cfg_real[:j] if j >= 0 else os.path.dirname(os.path.dirname(cfg_real))
    if root is None:
        return "elsewhere", None, None
    top = None
    probe = real
    while probe and not os.path.isdir(probe):  # a directory that was removed: judge its parent
        parent = os.path.dirname(probe)
        if parent == probe:
            break
        probe = parent
    out = _git(probe, "rev-parse", "--show-toplevel") if os.path.isdir(probe) else None
    if out:
        top = os.path.realpath(out)
    prefix = os.path.join(root, ".claude", "worktrees") + os.sep
    if top and top.startswith(prefix):
        slug = top[len(prefix):].split(os.sep)[0]
        return ("worktree", root, slug) if slug else ("elsewhere", root, None)
    if top is None:
        # Not a git checkout (yet): fall back to the path, as for a worktree that is being created.
        if i >= 0:
            slug = real[i + len(WORKTREES):].split(os.sep)[0]
            return ("worktree", root, slug) if slug else ("elsewhere", root, None)
        return "main", root, "_main"
    if top == root:
        return "main", root, "_main"
    return "elsewhere", root, None


def locate(cwd: Optional[str], cfg: Optional[str] = None) -> Tuple[Optional[str], Optional[str], bool]:
    """(project root, log slug, inside a harness worktree) for a session directory."""
    kind, root, slug = where(cwd, cfg)
    if kind == "elsewhere":
        return (root, "_main", False) if root else (None, None, False)
    return root, slug, kind == "worktree"


def log_dir(root: str) -> str:
    """Where run logs live: inside .git, which no worktree diff, `git add` or Edit rule reaches."""
    git_dir = os.path.join(root, ".git")
    if os.path.isdir(git_dir):
        return os.path.join(git_dir, "harness")
    return os.path.join(root, ".claude", "harness-logs")


def log_file(root: str, slug: str) -> str:
    return os.path.join(log_dir(root), slug + ".run.jsonl")


def read_log(root: str, slug: str) -> List[dict]:
    records = []
    try:
        with open(log_file(root, slug), encoding="utf-8") as fh:
            for line in fh:
                try:
                    rec = json.loads(line)
                except ValueError:
                    continue
                if isinstance(rec, dict):
                    records.append(rec)
    except OSError:
        pass
    return records


def _git(cwd: str, *args: str) -> Optional[str]:
    try:
        r = subprocess.run(["git", "-C", cwd] + list(args), capture_output=True, text=True, timeout=5)
    except Exception:
        return None
    return r.stdout.strip() if r.returncode == 0 else None


# --------------------------------------------------------------------------
# What a command is
# --------------------------------------------------------------------------
def redact(command: str) -> str:
    command = re.sub(r"://[^/\s:@]+(:[^/\s@]*)?@", "://***@", command)
    command = " ".join(command.split())
    return command if len(command) <= MAX_COMMAND else command[:MAX_COMMAND - 1] + "…"


def _gate_name(words: List[str], gates: Dict[str, str]) -> Optional[str]:
    words = guard.without_redirects(words)
    for name, cmd in gates.items():
        try:
            gw = shlex.split(cmd)
        except ValueError:
            continue
        if gw and words == gw:
            return name
    return None


def _git_sub(words: List[str]) -> Optional[str]:
    if not words or os.path.basename(words[0]) != "git":
        return None
    i = 1
    while i < len(words) and words[i].startswith("-"):
        i += 2 if words[i] in GIT_GLOBAL_WITH_VALUE and i + 1 < len(words) else 1
    return words[i] if i < len(words) else None


def _gh_pair(words: List[str]) -> Tuple[str, str]:
    if not words or os.path.basename(words[0]) != "gh":
        return "", ""
    pos, skip = [], False
    for a in words[1:]:
        if skip:
            skip = False
        elif a in ("-R", "--repo"):
            skip = True
        elif not a.startswith("-"):
            pos.append(a)
    return (pos[0] if pos else ""), (pos[1] if len(pos) > 1 else "")


def gate_call(command: str, gates: Dict[str, str]) -> Optional[Tuple[str, bool]]:
    """(gate name, wrapped) when the whole Bash call is one run of a configured gate, else None.

    Two forms count. The plain gate, alone (redirections allowed): the tool's exit code is its result.
    The skills' wrapper `out=$(<gate> 2>&1); code=$?; echo "$out" | tail -n N; echo "exit $code"`: the
    echoed exit code is its result. A gate inside `a || b`, `a && b`, `a; b`, a pipe or a substitution
    is not a gate run: its exit code would not be the gate's."""
    command = command.strip()
    m = WRAPPED_GATE.match(command)
    if m:
        for name, cmd in gates.items():
            if m.group("gate") == cmd:
                return name, True
        return None
    words = guard.parse_simple(command)
    if not words:
        return None
    words = guard.strip_wrappers(words)
    name = _gate_name(words, gates) if words else None
    return (name, False) if name else None


def classify(command: str, gates: Dict[str, str]) -> List[Tuple[str, Optional[str]]]:
    """Events worth logging in a Bash command: ("gate", name), ("commit", None), ("push", None), ("pr_create", None)."""
    call = gate_call(command, gates)
    if call:
        return [("gate", call[0])]
    found: List[Tuple[str, Optional[str]]] = []
    try:
        parsed = guard.parse(command)
    except Exception:
        return found
    for c in parsed:
        words = guard.strip_wrappers(c.words)
        if not words:
            continue
        sub = _git_sub(words)
        if sub in ("commit", "push"):
            found.append((sub, None))
        elif _gh_pair(words) == ("pr", "create"):
            found.append(("pr_create", None))
    return found


def exit_code(payload: dict, trust_echo: bool = False) -> Tuple[Optional[int], str]:
    """(exit code or None when unknown, where it came from: "tool" or "echoed").

    An `exit N` line in the output is believed only when `trust_echo` says the command was the skills'
    wrapper; anywhere else a command could print it (`make test || echo 'exit 0'`)."""
    event = payload.get("hook_event_name") or ""
    if event == "PostToolUseFailure" or ("error" in payload and "tool_response" not in payload):
        m = re.match(r"\s*Exit code (\d+)", str(payload.get("error", "")))
        return (int(m.group(1)) if m else None), "tool"
    if not trust_echo:
        return 0, "tool"
    resp = payload.get("tool_response")
    out = resp.get("stdout", "") if isinstance(resp, dict) else str(resp or "")
    lines = [ln.strip() for ln in str(out).splitlines() if ln.strip()]
    for ln in reversed(lines[-3:]):
        m = ECHOED_EXIT.match(ln)
        if m:
            return int(m.group(1)), "echoed"
    return 0, "tool"


# --------------------------------------------------------------------------
# Writing
# --------------------------------------------------------------------------
def _base_record(cwd: str, kind: str) -> dict:
    now = time.time()
    return {
        "ts": time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime(now)),
        "epoch": round(now, 3),
        "kind": kind,
        "branch": _git(cwd, "rev-parse", "--abbrev-ref", "HEAD"),
        "head": _git(cwd, "rev-parse", "--short", "HEAD"),
    }


def fingerprint(cwd: str) -> Optional[str]:
    """A hash of every file of the checkout that holds `cwd`: tracked files and untracked ones that are
    not ignored, by name, kind, executable bit and content. It does not depend on file times, on commits
    or on the index, so it changes when, and only when, what a gate would see changes.

    None when `cwd` is not in a git checkout. Files that a gate writes and git does not ignore change it."""
    top = _git(cwd, "rev-parse", "--show-toplevel")
    if not top:
        return None
    try:
        r = subprocess.run(["git", "-C", top, "ls-files", "-z", "-c", "-o", "--exclude-standard"],
                           capture_output=True, timeout=30)
    except Exception:
        return None
    if r.returncode != 0:
        return None
    names = sorted(set(n for n in r.stdout.decode("utf-8", "surrogateescape").split("\0") if n))
    h = hashlib.sha256()
    for name in names:
        path = os.path.join(top, name)
        h.update(name.encode("utf-8", "surrogateescape") + b"\0")
        try:
            st = os.lstat(path)
            if stat.S_ISLNK(st.st_mode):
                h.update(b"L" + os.readlink(path).encode("utf-8", "surrogateescape"))
            elif stat.S_ISREG(st.st_mode):
                h.update(b"X" if st.st_mode & 0o111 else b"F")
                with open(path, "rb") as fh:
                    for chunk in iter(lambda: fh.read(1 << 20), b""):
                        h.update(chunk)
            else:
                h.update(b"?")
        except OSError:
            h.update(b"D")  # tracked but deleted
        h.update(b"\1")
    return h.hexdigest()[:32]


def append(cfg: Optional[str], cwd: Optional[str], rec: dict) -> None:
    root, slug, _ = locate(cwd, cfg)
    if not root:
        return
    path = log_file(root, slug)
    try:
        size = os.path.getsize(path)
    except OSError:
        size = 0
    # Refusals are only a trail and stop first; gate runs are the evidence and are kept as long as
    # possible. Past the hard cap nothing more is written, and gates_status refuses (it never reads
    # a full log as a pass).
    if size > HARD_MAX_BYTES or (size > MAX_BYTES and rec.get("kind") in ("deny", "ask")):
        return
    os.makedirs(os.path.dirname(path), mode=0o700, exist_ok=True)
    fd = os.open(path, os.O_WRONLY | os.O_APPEND | os.O_CREAT, 0o600)
    with os.fdopen(fd, "a", encoding="utf-8") as fh:
        fh.write(json.dumps(rec, ensure_ascii=False) + "\n")


def _in_background(payload: dict) -> bool:
    """True when the Bash call was started with run_in_background (the tool returns at once)."""
    tin = payload.get("tool_input") or {}
    resp = payload.get("tool_response")
    return bool(tin.get("run_in_background")
                or (isinstance(resp, dict) and (resp.get("backgroundTaskId") or resp.get("background_task_id"))))


def handle(payload: dict) -> None:
    """PostToolUse / PostToolUseFailure: log the events found in a Bash command."""
    if payload.get("tool_name") != "Bash":
        return
    cfg = guard.find_config(payload)
    if not cfg:
        return
    command = str((payload.get("tool_input") or {}).get("command", ""))
    gates = config_gates(cfg)
    events = classify(command, gates)
    if not events:
        return
    cwd = payload.get("cwd") or os.getcwd()
    call = gate_call(command, gates)
    code, source = exit_code(payload, trust_echo=bool(call and call[1]))
    if _in_background(payload):
        # The call returned before the command finished: its exit code is not the command's result.
        code, source = None, "background"
    for kind, gate in events:
        rec = _base_record(cwd, kind)
        if gate:
            rec["gate"] = gate
            rec["tree"] = fingerprint(cwd)
        rec.update({"exit": code, "exit_source": source, "command": redact(command)})
        if payload.get("duration_ms") is not None:
            rec["duration_ms"] = payload.get("duration_ms")
        append(cfg, cwd, rec)


def log_decision(payload: dict, kind: str, reason: str) -> None:
    """The guard refused (`deny`) or asked about (`ask`) a tool call: record it. Never raises."""
    try:
        cfg = guard.find_config(payload)
        if not cfg:
            return
        cwd = payload.get("cwd") or os.getcwd()
        tin = payload.get("tool_input") or {}
        what = tin.get("command") or tin.get("file_path") or tin.get("path") or tin.get("pattern") or ""
        rec = _base_record(cwd, kind)
        rec.update({"tool": payload.get("tool_name"), "command": redact(str(what)), "reason": reason[:300]})
        append(cfg, cwd, rec)
    except Exception:
        pass


# --------------------------------------------------------------------------
# Evidence for the guard
# --------------------------------------------------------------------------
def gates_status(cwd: str, cfg: Optional[str], unattended: bool = False,
                 session_cwd: Optional[str] = None) -> Tuple[bool, str]:
    """(True, "") when every configured gate passed on exactly the files that are there now.

    `cwd` is the checkout the push or PR is about (after any `cd` or `git -C`), `session_cwd` where the
    session runs. Judged by the git checkout, not the path text:
      a worktree of the project      its own gate record is required;
      the project's main checkout    required for an unattended run and for a session that runs inside a
                                     worktree (`cd ../.. && git push`), not for a person working there;
      any other repository           refused: no gate record can exist for it.
    A config that cannot be read, or that lists no gates, refuses. A person can switch the check off for
    their own session with HARNESS_REQUIRE_GATES=false (never for unattended runs).
    """
    if not cfg:
        return True, ""
    if gates_switched_off(unattended):
        return True, ""
    if not os.path.isfile(cfg):
        return False, "the project config %s cannot be read, so the gates are unknown" % cfg
    kind, root, slug = where(cwd, cfg)
    if kind == "elsewhere":
        return False, ("%s is not a worktree of this project (.claude/worktrees/<name>) nor its main checkout; "
                       "push and open the PR from the task's worktree" % cwd)
    if kind == "main":
        origin = where(session_cwd, cfg)[0] if session_cwd else "main"
        if origin != "worktree" and not unattended:
            return True, ""
    gates = config_gates(cfg)
    if not gates:
        return False, "%s has no `gates:` block (at least `test` is required), so there is nothing to verify" % cfg
    if not os.path.isdir(cwd):
        return False, "the directory %s does not exist, so the gate record cannot be checked; use the worktree's real path" % cwd
    form = ("exactly as written" if unattended
            else "exactly as written, or as `out=$(<gate> 2>&1); code=$?; echo \"$out\" | tail -n 15; echo \"exit $code\"`")
    how = ("Run %s from %s, each as its own call %s, with nothing chained or piped, and push only "
           "when all pass after your last change."
           % (", ".join("`%s`" % g for g in gates.values()),
              "the worktree" if kind == "worktree" else "this checkout", form))
    try:
        if os.path.getsize(log_file(root, slug)) > HARD_MAX_BYTES:
            return False, "the run log for this checkout is full (%s); a person must archive it" % log_file(root, slug)
    except OSError:
        pass

    latest: Dict[str, dict] = {}
    for rec in read_log(root, slug):
        if rec.get("kind") == "gate" and rec.get("gate") in gates:
            latest[rec["gate"]] = rec
    missing = [gates[n] for n in gates if n not in latest]
    if missing:
        return False, "no recorded run of %s in this checkout. %s" % (", ".join("`%s`" % m for m in missing), how)
    failed = [gates[n] for n in gates if latest[n].get("exit") != 0]
    if failed:
        return False, "the last run of %s did not pass. %s" % (", ".join("`%s`" % f for f in failed), how)

    now = fingerprint(cwd)
    if now is None:
        return False, "cannot read the files of %s to check the gates are current (is it a git checkout?)" % cwd
    stale = [n for n in gates if latest[n].get("tree") != now]
    if stale:
        return False, "files in this checkout changed after the last run of %s. %s" % (
            ", ".join("`%s`" % gates[n] for n in stale), how)
    # A push or PR publishes commits. Files that are changed but not committed were what the gates saw,
    # while HEAD may be something else.
    if _git(cwd, "status", "--porcelain"):
        return False, ("%s has changes that are not committed, so what the gates ran on is not what would be "
                       "published. Commit them, then run the gates again. %s" % (cwd, how))
    return True, ""


# --------------------------------------------------------------------------
# What the run changed that decides whether its gates mean anything
# --------------------------------------------------------------------------
# A file that is a test by its name or its folder, whatever the stack.
TEST_PATH = re.compile(r"(^|/)(tests?|__tests__|specs?)/|(^|/)test_[^/]*\.py$|_test\.(py|go|rb|rs)$|\.(test|spec)\.[A-Za-z]+$")


def protected_patterns(cfg: str) -> List[str]:
    """`guard.protected_paths` from the config (a flow or block list), or []. A malformed one raises."""
    return list(guard.read_list(cfg, "protected_paths") or ())


def _matches(path: str, pattern: str) -> bool:
    """A pattern with no `/` matches the file name anywhere (`package.json`, `vitest.config.*`); one with a
    `/` matches the path from the repo root, `**` standing for any folders (`tests/**`)."""
    import fnmatch
    if "/" not in pattern:
        return fnmatch.fnmatchcase(os.path.basename(path), pattern)
    rx = re.escape(pattern).replace(r"\*\*", ".*").replace(r"\*", "[^/]*").replace(r"\?", "[^/]")
    return re.fullmatch(rx, path) is not None


# What counts as a test in a test file, and as a way to switch one off. Rough on purpose: they compare a
# file with its base version, so a rewrite that keeps the number of tests and skips nothing passes.
TEST_DECL = re.compile(r"(?m)^\s*(?:(?:it|test|describe)(?:\.\w+)*\s*\(|(?:async\s+)?def\s+test\w*|func\s+Test\w*"
                       r"|#\[test\]|@Test\b|(?:public\s+)?void\s+test\w*)")
TEST_OFF = re.compile(r"\.(?:skip|todo)\b|\b(?:xit|xdescribe|xtest)\s*\(|@pytest\.mark\.(?:skip|xfail)|@unittest\.(?:skip|expectedFailure)"
                      r"|\bt\.Skip\w*\(|#\[ignore\]|@Disabled\b|@Ignore\b")


def _weakened(top: str, mb: str, path: str) -> bool:
    """True when the test file has fewer tests than at the base, or more tests switched off."""
    try:
        old = subprocess.run(["git", "-C", top, "show", "%s:%s" % (mb, path)], capture_output=True, timeout=30)
        if old.returncode != 0:
            return False
        before = old.stdout.decode("utf-8", "replace")
        with open(os.path.join(top, path), "rb") as fh:
            after = fh.read().decode("utf-8", "replace")
    except Exception:
        return False
    return (len(TEST_DECL.findall(after)) < len(TEST_DECL.findall(before))
            or len(TEST_OFF.findall(after)) > len(TEST_OFF.findall(before)))


# Always protected, whatever the config says: the CI workflows. The server-side check (`gates.yml`) is
# what the gates mean once the pull request exists.
ALWAYS_PROTECTED = (".github/workflows/**",)


def _base_test_names(top: str, mb: str) -> Dict[str, List[str]]:
    """Test files of the base commit by file name: {"a.test.ts": ["src/a.test.ts"]}."""
    try:
        r = subprocess.run(["git", "-C", top, "ls-tree", "-r", "--name-only", "-z", mb],
                           capture_output=True, timeout=30)
    except Exception:
        return {}
    names: Dict[str, List[str]] = {}
    for path in r.stdout.decode("utf-8", "surrogateescape").split("\0"):
        if path and TEST_PATH.search(path):
            names.setdefault(os.path.basename(path), []).append(path)
    return names


def protected_changes(cwd: str, cfg: str) -> Optional[Dict[str, List[str]]]:
    """What a branch changed that lets it pass its own gates without fixing anything, against the base branch.

    {"changed": files matching `guard.protected_paths` (or a CI workflow) that were added, modified or deleted,
     "deleted_tests": test files that were deleted,
     "shadowed_tests": new test files with the name of a test that already exists elsewhere,
     "weakened_tests": existing test files that now hold fewer tests or more skipped ones}.
    Adding a test with a new name never counts (a new test is the point). None when the comparison cannot be made."""
    base = config_value(cfg, "base_branch")
    top = _git(cwd, "rev-parse", "--show-toplevel")
    if not base or not top:
        return None
    mb = _git(cwd, "merge-base", "origin/%s" % base, "HEAD")
    if not mb:
        return None
    try:
        r = subprocess.run(["git", "-C", top, "diff", "--name-status", "--no-renames", "-z", mb],
                           capture_output=True, timeout=30)
    except Exception:
        return None
    if r.returncode != 0:
        return None
    parts = [p for p in r.stdout.decode("utf-8", "surrogateescape").split("\0") if p]
    # `git diff` does not show files that git does not know yet; they count as added
    try:
        u = subprocess.run(["git", "-C", top, "ls-files", "-z", "-o", "--exclude-standard"],
                           capture_output=True, timeout=30)
    except Exception:
        return None
    if u.returncode != 0:
        return None
    for path in u.stdout.decode("utf-8", "surrogateescape").split("\0"):
        if path:
            parts += ["A", path]
    patterns = protected_patterns(cfg) + list(ALWAYS_PROTECTED)
    changed, deleted, shadowed, weakened = [], [], [], []
    base_tests: Optional[Dict[str, List[str]]] = None
    for status, path in zip(parts[0::2], parts[1::2]):
        if not path:
            continue
        if any(_matches(path, pat) for pat in patterns):
            changed.append(path)   # also when added: a new vitest.config.* decides what the gates run
        elif status.startswith("A") and TEST_PATH.search(path):
            if base_tests is None:
                base_tests = _base_test_names(top, mb)
            if os.path.basename(path) in base_tests:
                shadowed.append(path)
        if status.startswith("D") and TEST_PATH.search(path):
            deleted.append(path)
        if status.startswith("M") and TEST_PATH.search(path) and _weakened(top, mb, path):
            weakened.append(path)
    return {"changed": sorted(set(changed)), "deleted_tests": sorted(set(deleted)),
            "shadowed_tests": sorted(set(shadowed)), "weakened_tests": sorted(set(weakened))}


def protected_status(cwd: str, cfg: Optional[str]) -> Tuple[bool, str]:
    """(True, "") when the branch changed no protected file and deleted no test; else why not.
    An unattended run that cannot say refuses."""
    if not cfg:
        return True, ""
    found = protected_changes(cwd, cfg)
    if found is None:
        return False, ("cannot compare this branch with origin/%s to see whether it changed protected files "
                       "or deleted tests (git fetch origin %s)" % (config_value(cfg, "base_branch"),
                                                                   config_value(cfg, "base_branch")))
    return not any(found.values()), describe_changes(found)


def describe_changes(found: Dict[str, List[str]]) -> str:
    parts = []
    if found["changed"]:
        parts.append("added or changed protected files (guard.protected_paths, CI workflows): %s"
                     % ", ".join(found["changed"]))
    if found["deleted_tests"]:
        parts.append("deleted test files: %s" % ", ".join(found["deleted_tests"]))
    if found.get("weakened_tests"):
        parts.append("test files with fewer tests or more skipped ones than at the base: %s"
                     % ", ".join(found["weakened_tests"]))
    if found.get("shadowed_tests"):
        parts.append("new test files named like an existing test (they can replace it): %s"
                     % ", ".join(found["shadowed_tests"]))
    return "; ".join(parts)


# --------------------------------------------------------------------------
# Verify a result against the log
# --------------------------------------------------------------------------
SUCCESS = ("pr_opened", "auto_merge_queued")


def verify(root: str, slug: str) -> Tuple[int, List[str]]:
    """Check `<slug>.result.json` against the run log: (exit code, lines to print).

    Only a gate claimed as `passed` is checked. It must be a configured gate whose last logged
    run exited 0 on exactly the files the worktree has now. A result that reports success
    must also name every configured gate (result.py enforces it, a hand-written file may not). 0 the claims match, 1 one does
    not (the lines name the gate), 2 a file that the check needs is missing or unreadable.
    """
    folder = os.path.join(root, ".claude", "worktrees")
    result_path = os.path.join(folder, slug + ".result.json")
    try:
        with open(result_path, encoding="utf-8") as fh:
            data = json.load(fh)
        claimed = data["gates"]
        claims = sorted(n for n, v in claimed.items() if v == "passed")
        not_configured = sorted(n for n, v in claimed.items() if v == "not configured")
    except (OSError, ValueError, KeyError, AttributeError, TypeError) as exc:
        return 2, ["cannot read the result %s: %s" % (result_path, exc)]
    cfg = os.path.join(root, ".harness", "config.yaml")
    gates = config_gates(cfg)
    problems = ["gate %s: the result says it is not configured, but the config has it" % n
                for n in not_configured if n in gates]
    if data.get("status") in SUCCESS:
        problems += ["gate %s: the run reports success, but the result leaves out this configured gate" % n
                     for n in sorted(gates) if n not in claimed]
    if data.get("status") in SUCCESS:
        wt = os.path.join(folder, slug)
        found = protected_changes(wt, cfg) if os.path.isdir(wt) else None
        if found and (found["changed"] or found["deleted_tests"]):
            problems.append("the run reports success, but it %s: a person must review it" % describe_changes(found))
    if not claims:
        return (1, problems) if problems else (0, ["no gate is claimed as passed; nothing to check"])
    if not os.path.isfile(log_file(root, slug)):
        return 2, ["no run log for %s: %s is missing" % (slug, log_file(root, slug))]
    worktree = os.path.join(folder, slug)
    if not os.path.isdir(worktree):
        return 2, ["the worktree %s is missing, so its files cannot be checked against the gate runs" % worktree]
    now = fingerprint(worktree)
    if now is None:
        return 2, ["cannot read the files of %s to check the gates are current" % worktree]
    latest: Dict[str, dict] = {}
    for rec in read_log(root, slug):
        if rec.get("kind") == "gate":
            latest[rec.get("gate")] = rec
    for name in claims:
        rec = latest.get(name)
        if name not in gates:
            problems.append("gate %s: the result says it passed, but the config has no such gate" % name)
        elif rec is None:
            problems.append("gate %s: the result says it passed, but the run log has no run of it" % name)
        elif rec.get("exit") != 0:
            problems.append("gate %s: the result says it passed, but its last run exited %s" % (name, rec.get("exit")))
        elif rec.get("tree") != now:
            problems.append("gate %s: the result says it passed, but the files changed after its last run" % name)
    return (1, problems) if problems else (0, ["every gate claimed as passed is shown passing: %s" % ", ".join(claims)])


# --------------------------------------------------------------------------
# Output
# --------------------------------------------------------------------------
def summary(path: str) -> str:
    rows = []
    try:
        with open(path, encoding="utf-8") as fh:
            for line in fh:
                try:
                    r = json.loads(line)
                except ValueError:
                    continue
                kind = r.get("kind", "?")
                detail = r.get("gate") or r.get("tool") or ""
                code = r.get("exit")
                outcome = ("exit %s" % code) if kind in ("gate", "commit", "push", "pr_create") else (r.get("reason") or "")
                rows.append("%s  %-9s %-7s %-8s %s" % (
                    (r.get("ts") or "")[11:19], kind, detail, r.get("head") or "-", outcome))
    except OSError as exc:
        return "cannot read %s: %s" % (path, exc)
    return "\n".join(rows) if rows else "(no records)"


def main(argv: List[str]) -> int:
    if len(argv) >= 2 and argv[1] == "verify":
        if len(argv) != 3 or not re.match(r"^[A-Za-z0-9_][A-Za-z0-9._-]*$", argv[2]):
            print("usage: runlog.py verify <slug>", file=sys.stderr)
            return 2
        cwd = os.getcwd()
        root, _, _ = locate(cwd, guard.find_config({"cwd": cwd}))
        if not root:
            print("no harness project here (.harness/config.yaml not found)", file=sys.stderr)
            return 2
        code, lines = verify(root, argv[2])
        print("\n".join(lines), file=sys.stderr if code else sys.stdout)
        return code
    if len(argv) >= 3 and argv[1] == "summary":
        print(summary(argv[2]))
        return 0
    try:
        payload = json.load(sys.stdin)
        handle(payload)
    except Exception:
        pass  # logging must never break a session
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv))
