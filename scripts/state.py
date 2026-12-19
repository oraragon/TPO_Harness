#!/usr/bin/env python3
"""The clock and the round counter of an unattended run (stdlib only, Python 3.9+).

    state.py start <slug>       start the clock (the first call wins; later calls change nothing)
    state.py iteration <slug>   count one more round of fixing, unless the limit is already reached
    state.py check <slug>       print where the run stands

Each prints one JSON line:
    {"slug", "iterations", "minutes", "max_iterations", "max_minutes", "stop"}
where `stop` is null, "limit-minutes" (the time is up) or, for `iteration` only, "limit-iterations" (the round
may not start: `limits.max_review_iterations` rounds were already used). Exit 0 while the run may go on, 3 once
`stop` is set, 2 for a wrong call or a missing start, 1 when the state cannot be read or written. Reaching the
number of rounds is not a stop by itself: finishing the last allowed round and passing is a success.

Why a script: `limits.max_minutes` and `limits.max_review_iterations` were counted by the model, with
`date +%s` and its own arithmetic, which a small model gets wrong. The state lives in the project's
`.git/harness/<slug>.state.json`, outside what an agent can write, and `result.py` takes `minutes` and
`iterations` from it, not from the draft. Limits are read from `.harness/config.yaml`
(`limits.max_review_iterations`, `limits.max_minutes`).
"""
from __future__ import annotations

import json
import os
import re
import sys
import time
from typing import List, Optional

HERE = os.path.dirname(os.path.abspath(__file__))
if HERE not in sys.path:
    sys.path.insert(0, HERE)
import guard  # noqa: E402
import runlog  # noqa: E402

SLUG = re.compile(r"^[A-Za-z0-9_][A-Za-z0-9._-]*$")
STOP_EXIT = 3


def state_file(root: str, slug: str) -> str:
    return os.path.join(runlog.log_dir(root), slug + ".state.json")


def read_state(root: str, slug: str) -> Optional[dict]:
    """The recorded state, or None when the run never started its clock."""
    try:
        with open(state_file(root, slug), encoding="utf-8") as fh:
            data = json.load(fh)
        float(data["started"])
        int(data["iterations"])
        return data
    except (OSError, ValueError, KeyError, TypeError):
        return None


def limits(cfg: str) -> tuple:
    def number(key: str) -> Optional[float]:
        value = runlog.config_value(cfg, key)
        try:
            return float(value) if value is not None else None
        except ValueError:
            return None
    return number("max_review_iterations"), number("max_minutes")


def status(root: str, slug: str, cfg: str, now: Optional[float] = None, new_round: bool = False) -> Optional[dict]:
    """Where the run stands, or None when it has no state. `new_round`: a round of fixing is about to start."""
    state = read_state(root, slug)
    if state is None:
        return None
    now = time.time() if now is None else now
    max_iterations, max_minutes = limits(cfg)
    minutes = max(0.0, (now - float(state["started"])) / 60.0)
    iterations = int(state["iterations"])
    stop = None
    if max_minutes is not None and minutes >= max_minutes:
        stop = "limit-minutes"
    elif new_round and max_iterations is not None and iterations >= max_iterations:
        stop = "limit-iterations"
    return {"slug": slug, "iterations": iterations, "minutes": round(minutes, 1),
            "max_iterations": max_iterations, "max_minutes": max_minutes, "stop": stop}


def _write(root: str, slug: str, state: dict) -> None:
    path = state_file(root, slug)
    os.makedirs(os.path.dirname(path), mode=0o700, exist_ok=True)
    with open(path + ".tmp", "w", encoding="utf-8") as fh:
        json.dump(state, fh)
    os.replace(path + ".tmp", path)


def run(command: str, slug: str, root: str, cfg: str, now: Optional[float] = None) -> tuple:
    """(exit code, message) for one command."""
    now = time.time() if now is None else now
    if command == "start":
        if read_state(root, slug) is None:
            _write(root, slug, {"started": now, "iterations": 0})
    elif command == "iteration":
        state = read_state(root, slug)
        if state is None:
            return 2, "no clock for %s: run `state.py start %s` first" % (slug, slug)
        current = status(root, slug, cfg, now, new_round=True)
        if current["stop"]:
            return STOP_EXIT, json.dumps(current)  # the round does not start and is not counted
        state["iterations"] = int(state["iterations"]) + 1
        _write(root, slug, state)
    elif command != "check":
        return 2, "usage: state.py start|iteration|check <slug>"
    current = status(root, slug, cfg, now)
    if current is None:
        return 2, "no clock for %s: run `state.py start %s` first" % (slug, slug)
    return (STOP_EXIT if current["stop"] else 0), json.dumps(current)


def main(argv: List[str]) -> int:
    if len(argv) != 3 or argv[1] not in ("start", "iteration", "check") or not SLUG.match(argv[2]):
        print("usage: state.py start|iteration|check <slug>", file=sys.stderr)
        return 2
    cwd = os.getcwd()
    cfg = guard.find_config({"cwd": cwd})
    root = runlog.where(cwd, cfg)[1] if cfg else None
    if not root:
        print("no harness project here (.harness/config.yaml not found)", file=sys.stderr)
        return 2
    try:
        code, message = run(argv[1], argv[2], root, cfg)
    except OSError as exc:
        print("cannot use the state of %s: %s" % (argv[2], exc), file=sys.stderr)
        return 1
    print(message, file=sys.stderr if code == 2 else sys.stdout)
    return code


if __name__ == "__main__":
    sys.exit(main(sys.argv))
