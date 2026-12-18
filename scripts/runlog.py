#!/usr/bin/env python3
"""Execution log and gate evidence for the TPO harness (stdlib only, Python 3.9+).

Two jobs:

1. Hook (PostToolUse and PostToolUseFailure, Bash only): append one JSON line to a
   git-ignored run log for each gate command, `git commit`, `git push` and
   `gh pr create` that ran, with its exit code. The harness writes the log, not the
   model. The guard also appends the commands it denied or asked about.
2. Evidence: `gates_status()` tells the guard whether every configured gate passed,
   after the last change to the branch's files, before a `git push` or `gh pr create`.

Where the log lives: `<project root>/.claude/worktrees/<slug>.run.jsonl` for a session
inside the worktree `<slug>`, and `<project root>/.claude/worktrees/_main.run.jsonl`
otherwise. That folder is ignored by git.

This is a guardrail against forgetting, not a security boundary: a command written to
look like a passing gate would be recorded as one. It records no command output.

CLI: `python3 runlog.py summary <log file>` prints a readable table.
     `python3 runlog.py verify <slug>` checks `<slug>.result.json` against the run log (exit 0
     the claims match, 1 a gate claimed as passed is not shown passing, 2 a file is missing).
"""
from __future__ import annotations

import json
import os
import re
import shlex
import subprocess
import sys
import time
from typing import Dict, List, Optional, Tuple

HERE = os.path.dirname(os.path.abspath(__file__))
if HERE not in sys.path:
    sys.path.insert(0, HERE)
import guard  # noqa: E402

WORKTREES = os.sep + ".claude" + os.sep + "worktrees" + os.sep
MAX_BYTES = 2 * 1024 * 1024
MAX_COMMAND = 240
SLACK_SECONDS = 1.0
GIT_GLOBAL_WITH_VALUE = ("-C", "-c", "--git-dir", "--work-tree", "--namespace", "--exec-path")
ECHOED_EXIT = re.compile(r"^exit (\d{1,3})$")
REDIRECT = re.compile(r"^(\d*[<>].*|&>.*)$")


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


def require_gates(cfg: str) -> bool:
    """`guard.require_gates` in the config; on unless it says false."""
    return (config_value(cfg, "require_gates") or "true").lower() not in ("false", "no", "off", "0")


# --------------------------------------------------------------------------
# Where things live
# --------------------------------------------------------------------------
def locate(cwd: Optional[str], cfg: Optional[str] = None) -> Tuple[Optional[str], Optional[str], bool]:
    """(project root, log slug, inside a harness worktree) for a session directory."""
    cwd = os.path.abspath(cwd or os.getcwd())
    i = cwd.find(WORKTREES)
    if i >= 0:
        slug = cwd[i + len(WORKTREES):].split(os.sep)[0]
        if slug:
            return cwd[:i], slug, True
    if cfg:
        return os.path.dirname(os.path.dirname(os.path.abspath(cfg))), "_main", False
    return None, None, False


def log_file(root: str, slug: str) -> str:
    return os.path.join(root, ".claude", "worktrees", slug + ".run.jsonl")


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


def _is_redirect(word: str) -> bool:
    return REDIRECT.match(word) is not None


def _gate_name(words: List[str], gates: Dict[str, str]) -> Optional[str]:
    for name, cmd in gates.items():
        try:
            gw = shlex.split(cmd)
        except ValueError:
            continue
        if gw and words[:len(gw)] == gw and all(_is_redirect(w) for w in words[len(gw):]):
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


def classify(command: str, gates: Dict[str, str]) -> List[Tuple[str, Optional[str]]]:
    """Events worth logging in a Bash command: ("gate", name), ("commit", None), ("push", None), ("pr_create", None)."""
    found: List[Tuple[str, Optional[str]]] = []
    try:
        parsed = guard.parse(command)
    except Exception:
        return found
    for c in parsed:
        words = guard.strip_wrappers(c.words)
        if not words:
            continue
        name = _gate_name(words, gates)
        if name:
            found.append(("gate", name))
            continue
        sub = _git_sub(words)
        if sub in ("commit", "push"):
            found.append((sub, None))
        elif _gh_pair(words) == ("pr", "create"):
            found.append(("pr_create", None))
    return found


def exit_code(payload: dict) -> Tuple[Optional[int], str]:
    """(exit code or None when unknown, where it came from: "tool" or "echoed")."""
    event = payload.get("hook_event_name") or ""
    if event == "PostToolUseFailure" or ("error" in payload and "tool_response" not in payload):
        m = re.match(r"\s*Exit code (\d+)", str(payload.get("error", "")))
        return (int(m.group(1)) if m else None), "tool"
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


def append(cfg: Optional[str], cwd: Optional[str], rec: dict) -> None:
    root, slug, _ = locate(cwd, cfg)
    if not root:
        return
    path = log_file(root, slug)
    try:
        if os.path.getsize(path) > MAX_BYTES:
            return
    except OSError:
        pass
    os.makedirs(os.path.dirname(path), exist_ok=True)
    fd = os.open(path, os.O_WRONLY | os.O_APPEND | os.O_CREAT, 0o600)
    with os.fdopen(fd, "a", encoding="utf-8") as fh:
        fh.write(json.dumps(rec, ensure_ascii=False) + "\n")


def handle(payload: dict) -> None:
    """PostToolUse / PostToolUseFailure: log the events found in a Bash command."""
    if payload.get("tool_name") != "Bash":
        return
    cfg = guard.find_config(payload)
    if not cfg:
        return
    command = str((payload.get("tool_input") or {}).get("command", ""))
    events = classify(command, config_gates(cfg))
    if not events:
        return
    cwd = payload.get("cwd") or os.getcwd()
    code, source = exit_code(payload)
    for kind, gate in events:
        rec = _base_record(cwd, kind)
        if gate:
            rec["gate"] = gate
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
def _changed_files(cwd: str, base: str) -> Optional[List[str]]:
    top = _git(cwd, "rev-parse", "--show-toplevel")
    names = _git(cwd, "diff", "--name-only", "origin/%s...HEAD" % base)
    if top is None or names is None:
        return None
    return [os.path.join(top, n) for n in names.splitlines() if n]


def _newest_mtime(paths: List[str]) -> Tuple[float, str]:
    newest, which = 0.0, ""
    for p in paths:
        try:
            m = os.path.getmtime(p)
        except OSError:
            continue  # deleted in this branch
        if m > newest:
            newest, which = m, p
    return newest, which


def gates_status(cwd: str, cfg: Optional[str], unattended: bool = False) -> Tuple[bool, str]:
    """(True, "") when every configured gate passed after the branch's last file change.

    Applies only inside a harness worktree of a project that configures gates and does not
    set `guard.require_gates: false`; anywhere else it returns (True, "").
    """
    if not cfg:
        return True, ""
    gates = config_gates(cfg)
    if not gates or not require_gates(cfg):
        return True, ""
    root, slug, in_worktree = locate(cwd, cfg)
    if not in_worktree or not root:
        return True, ""
    if not os.path.isdir(cwd):
        return False, "the directory %s does not exist, so the gate record cannot be checked; use the worktree's real path" % cwd
    # The headless profile allows a gate only as the plain command; the tool then reports its exit code.
    form = ("exactly as written, with nothing around it" if unattended
            else "(out=$(<gate> 2>&1); code=$?; ...; echo \"exit $code\")")
    how = ("Run %s from the worktree, each as its own call %s, and push only when all pass after your last edit."
           % (", ".join("`%s`" % g for g in gates.values()), form))

    latest: Dict[str, dict] = {}
    for rec in read_log(root, slug):
        if rec.get("kind") == "gate" and rec.get("gate") in gates:
            latest[rec["gate"]] = rec
    missing = [gates[n] for n in gates if n not in latest]
    if missing:
        return False, "no recorded run of %s in this worktree. %s" % (", ".join("`%s`" % m for m in missing), how)
    failed = [gates[n] for n in gates if latest[n].get("exit") != 0]
    if failed:
        return False, "the last run of %s did not pass. %s" % (", ".join("`%s`" % f for f in failed), how)

    base = config_value(cfg, "base_branch")
    if not base:
        return False, "cannot tell which files changed: git.base_branch is missing from .harness/config.yaml"
    files = _changed_files(cwd, base)
    if files is None:
        return False, ("cannot compare this branch with origin/%s to check the gates are current; "
                       "fetch it first (git fetch origin %s)" % (base, base))
    newest, which = _newest_mtime(files)
    stale = [n for n in gates if float(latest[n].get("epoch") or 0) + SLACK_SECONDS < newest]
    if stale:
        clock = lambda t: time.strftime("%H:%M:%S", time.localtime(t))
        oldest = min(float(latest[n].get("epoch") or 0) for n in stale)
        return False, "files in this branch changed after the last run of %s (newest change: %s at %s; that gate ran at %s). %s" % (
            ", ".join("`%s`" % gates[n] for n in stale), os.path.relpath(which, cwd), clock(newest), clock(oldest), how)
    return True, ""


# --------------------------------------------------------------------------
# Verify a result against the log
# --------------------------------------------------------------------------
SUCCESS = ("pr_opened", "auto_merge_queued")


def verify(root: str, slug: str) -> Tuple[int, List[str]]:
    """Check `<slug>.result.json` against the run log: (exit code, lines to print).

    Only a gate claimed as `passed` is checked. It must be a configured gate whose last logged
    run exited 0, after the newest change to the branch's files. A result that reports success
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
    if not claims:
        return (1, problems) if problems else (0, ["no gate is claimed as passed; nothing to check"])
    if not os.path.isfile(log_file(root, slug)):
        return 2, ["no run log for %s: %s is missing" % (slug, log_file(root, slug))]
    worktree = os.path.join(folder, slug)
    if not os.path.isdir(worktree):
        return 2, ["the worktree %s is missing, so the files' change times cannot be checked" % worktree]
    base = config_value(cfg, "base_branch")
    files = _changed_files(worktree, base) if base else None
    if files is None:
        return 2, ["cannot compare the branch with origin/%s (git.base_branch, `git fetch` it) to check the gates are current" % base]
    newest, which = _newest_mtime(files)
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
        elif float(rec.get("epoch") or 0) + SLACK_SECONDS < newest:
            problems.append("gate %s: the result says it passed, but %s changed after its last run" % (
                name, os.path.relpath(which, worktree)))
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
