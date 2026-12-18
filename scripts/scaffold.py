#!/usr/bin/env python3
"""Create a new project that is ready for the harness: the same result every time, with no model.

    scaffold.py --stack vite-ts-game --name lab-game-x [--owner ACCOUNT] [--dir PARENT]
    scaffold.py --list

--list prints the stacks as JSON (name, description, gates) and changes nothing,
so whoever picks a stack reads the choices from here, not from memory.

Writes the project in PARENT/NAME (default: here), installs its locked
dependencies and runs its gates. Only then does it create the private GitHub
repository, push `main` and `development`, and create the harness labels.
Prints one JSON summary on stdout and exits 1 on any failure; the summary says
whether a repository was left behind. Stdlib only.
"""
import argparse
import json
import os
import re
import shutil
import subprocess
import sys

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
TEMPLATES = os.path.join(ROOT, "templates")
STACKS = os.path.join(TEMPLATES, "stacks")
NAME = re.compile(r"[a-z0-9][a-z0-9-]{0,99}")
OWNER = re.compile(r"[A-Za-z0-9][A-Za-z0-9-]*")
# Push with the account `gh` is logged in as, whatever git's own credential helper holds.
PUSH = ["-c", "credential.helper=", "-c", "credential.helper=!gh auth git-credential", "push", "-u", "origin"]


class Failed(Exception):
    pass


def run(args, cwd, what=None, timeout=600):
    """The output of a command that must succeed."""
    try:
        done = subprocess.run(args, cwd=cwd, capture_output=True, text=True, timeout=timeout)
    except (OSError, subprocess.TimeoutExpired) as exc:
        raise Failed("%s: %s" % (what or " ".join(args), exc))
    if done.returncode != 0:
        tail = "\n".join((done.stderr.strip() or done.stdout.strip()).splitlines()[-10:])
        raise Failed("%s failed: %s" % (what or " ".join(args), tail))
    return done.stdout.strip()


def read(*parts):
    with open(os.path.join(*parts), encoding="utf-8") as fh:
        return fh.read()


def write(path, text):
    os.makedirs(os.path.dirname(path), exist_ok=True)
    with open(path, "w", encoding="utf-8") as fh:
        fh.write(text)


def fill(text, values):
    for key, value in values.items():
        text = text.replace("{{%s}}" % key, value)
    return text


def repository(repo, cwd):
    """The repository as `gh` sees it, or None when there is none. Any other answer is a failure."""
    try:
        done = subprocess.run(["gh", "repo", "view", repo, "--json", "url,name"], cwd=cwd,
                              capture_output=True, text=True, timeout=60)
    except (OSError, subprocess.TimeoutExpired) as exc:
        raise Failed("could not run gh: %s" % exc)
    if done.returncode == 0:
        return json.loads(done.stdout)
    if "Could not resolve to a Repository" in done.stderr:
        return None
    raise Failed("could not ask GitHub whether %s exists: %s" % (repo, done.stderr.strip()))


def preflight(args, result):
    """Everything that can be checked before anything is written."""
    missing = [tool for tool in ("git", "gh", "node", "npm", "npx") if not shutil.which(tool)]
    if missing:
        raise Failed("not installed: %s" % ", ".join(missing))
    parent = os.path.abspath(args.dir)
    if not os.path.isdir(parent):
        raise Failed("no such folder: %s" % parent)
    inside = subprocess.run(["git", "-C", parent, "rev-parse", "--git-dir"], capture_output=True)
    if inside.returncode == 0:
        raise Failed("%s is inside a git repository; give another --dir" % parent)
    path = os.path.join(parent, args.name)
    if os.path.lexists(path):
        raise Failed("%s already exists" % path)
    owner = args.owner or run(["gh", "api", "user", "--jq", ".login"], parent, "reading the gh account")
    repo = "%s/%s" % (owner, args.name)
    if repository(repo, parent):
        raise Failed("the repository %s already exists" % repo)
    author = {}
    for key, given in (("name", args.author_name), ("email", args.author_email)):
        value = given
        if not value:
            done = subprocess.run(["git", "config", "user." + key], cwd=parent, capture_output=True, text=True)
            value = done.stdout.strip()
        if not value or any(c in value for c in '"\\\n{}'):
            raise Failed("no usable author %s: set git user.%s or pass --author-%s" % (key, key, key))
        author["author_" + key] = value
    result["repo"], result["path"] = repo, path
    return author


def project_settings(headless):
    settings = json.loads(read(TEMPLATES, "settings.json"))
    # The template already denies a push to main; `development` is protected too.
    settings["permissions"]["deny"].append("Bash(git push * development)")
    if headless:
        # An `ask` rule wins over the profile's `allow`; the guard asks before a push instead.
        del settings["permissions"]["ask"]
    return settings


def unattended_profile(stack, deny, author):
    # A rule that names a version of the plugin would stop matching after an update.
    plugin = "/".join("*" if re.fullmatch(r"\d+\.\d+\.\d+", part) else part for part in ROOT.split(os.sep))
    values = {"<plugin_root>": plugin, "<branch_prefix>": stack["branch_prefix"],
              "<test_file>": stack["test_file"]}
    values.update(("<gates.%s>" % name, command) for name, command in stack["gates"].items())
    profile = json.loads(read(TEMPLATES, "settings.unattended.json"))
    rules = []
    for rule in profile["permissions"]["allow"]:
        for key, value in values.items():
            rule = rule.replace(key, value)
        if "<gates." not in rule:  # a gate this stack does not have
            rules.append(rule)
    profile["permissions"].update(deny=deny, allow=rules)
    # The commit identity travels in the environment, so the commit rule needs no `-c` before the subcommand.
    for key, value in profile["env"].items():
        profile["env"][key] = value.replace("<git.author_name>", author["author_name"]) \
                                   .replace("<git.author_email>", author["author_email"])
    return json.dumps(profile, indent=2) + "\n"


def generate(args, stack, author, path):
    source = os.path.join(STACKS, args.stack)
    values = dict(author, name=args.name)
    for folder, _, names in os.walk(os.path.join(source, "files")):
        for name in names:
            relative = os.path.relpath(os.path.join(folder, name), os.path.join(source, "files"))
            # `.gitignore` is stored without the dot, so it does not act on this repository.
            target = ".gitignore" if relative == "gitignore" else relative
            write(os.path.join(path, target), fill(read(folder, name), values))
    gates = "\n".join("  %s: %s" % item for item in stack["gates"].items())
    config = fill(read(source, "harness.config.yaml"),
                  dict(values, gates=gates, test_file=stack["test_file"], branch_prefix=stack["branch_prefix"]))
    write(os.path.join(path, ".harness", "config.yaml"), config)
    section = re.sub(r"\n<!--.*?-->\n", "", read(TEMPLATES, "CLAUDE.md"), flags=re.S)
    write(os.path.join(path, "CLAUDE.md"), fill(read(source, "CLAUDE.md"), values) + "\n" + section)
    settings = project_settings(args.headless_profile)
    write(os.path.join(path, ".claude", "settings.json"), json.dumps(settings, indent=2) + "\n")
    if args.headless_profile:
        write(os.path.join(path, ".claude", "settings.unattended.json"),
              unattended_profile(stack, settings["permissions"]["deny"], author))


def check_gates(stack, path, result):
    run(["npm", "ci", "--no-audit", "--no-fund"], path, "installing the dependencies")
    for name, command in stack["gates"].items():
        result["gates"][name] = "failed"
        run(command.split(), path, "the %s gate" % name)
        result["gates"][name] = "passed"


def commit(args, author, path):
    run(["git", "init", "-q", "-b", "main"], path)
    run(["git", "add", "-A"], path)
    tracked = run(["git", "ls-files"], path).splitlines()
    ignored = [p for p in (".harness/config.yaml", ".claude/settings.json", "CLAUDE.md", "package-lock.json")
               if p not in tracked]
    if ignored:
        raise Failed("your git ignore rules leave out %s" % ", ".join(ignored))
    run(["git", "-c", "user.name=" + author["author_name"], "-c", "user.email=" + author["author_email"],
         "commit", "-q", "-m", "chore: scaffold the project from %s" % args.stack], path, "the first commit")


def publish(path, result):
    repo = result["repo"]
    result["repo_created"] = "unknown"  # a create that fails can still have created it
    try:
        run(["gh", "repo", "create", repo, "--private"], path, "creating the repository")
    except Failed:
        result["repo_created"] = bool(repository(repo, path))
        raise
    result["repo_created"] = True
    view = repository(repo, path)
    if not view:
        raise Failed("GitHub does not show %s right after creating it" % repo)
    result["repo_url"] = url = view["url"]
    run(["git", "remote", "add", "origin", url + ".git" if url.startswith("https://") else url], path)
    run(["git"] + PUSH + ["main"], path, "pushing main")
    run(["git", "branch", "development"], path)
    run(["git"] + PUSH + ["development"], path, "pushing development")
    run(["git", "remote", "set-head", "origin", "main"], path)
    run(["git", "switch", "-q", "development"], path)
    run([sys.executable, os.path.join(ROOT, "scripts", "issues.py"), "labels"], path, "creating the labels")


def matching(pattern):
    def check(value):
        if not pattern.fullmatch(value):
            raise argparse.ArgumentTypeError("%r is not allowed here (%s)" % (value, pattern.pattern))
        return value
    return check


def stacks():
    """Every stack: its name, what it is for and its gates."""
    found = []
    for name in sorted(os.listdir(STACKS)):
        stack = json.loads(read(STACKS, name, "stack.json"))
        found.append({"stack": name, "description": stack.get("description", ""), "gates": stack["gates"]})
    return found


def main(argv=None):
    parser = argparse.ArgumentParser(prog="scaffold.py", description="Create a project ready for the harness.")
    parser.add_argument("--list", action="store_true", help="print the stacks as JSON and stop")
    parser.add_argument("--stack", choices=sorted(os.listdir(STACKS)))
    parser.add_argument("--name", type=matching(NAME), help="lower case letters, digits and -")
    parser.add_argument("--owner", type=matching(OWNER), help="default: the account gh is logged in as")
    parser.add_argument("--dir", default=".", help="the folder to create the project in (default: here)")
    parser.add_argument("--author-name", help="default: git config user.name")
    parser.add_argument("--author-email", help="default: git config user.email")
    parser.add_argument("--headless-profile", action="store_true",
                        help="also set the project up for unattended runs on this machine")
    args = parser.parse_args(argv)
    if args.list:
        print(json.dumps(stacks(), indent=2))
        return 0
    if not args.stack or not args.name:
        parser.error("--stack and --name are required (or --list)")
    stack = json.loads(read(STACKS, args.stack, "stack.json"))
    result = {"ok": False, "stack": args.stack, "repo": None, "repo_url": None, "repo_created": False,
              "path": None, "branches": {"default": "main", "base": "development"}, "gates": {},
              "headless_profile": args.headless_profile, "error": None}
    ours = None  # the folder this run made, to remove again if nothing was published
    try:
        author = preflight(args, result)
        os.mkdir(result["path"])
        ours = result["path"]
        generate(args, stack, author, ours)
        check_gates(stack, ours, result)
        commit(args, author, ours)
        publish(ours, result)
        result["ok"] = True
    except (Failed, OSError, ValueError) as exc:
        result["error"] = str(exc)
    finally:
        if ours and not result["ok"] and result["repo_created"] is False:
            shutil.rmtree(ours, ignore_errors=True)
        print(json.dumps(result, indent=2))
    return 0 if result["ok"] else 1


if __name__ == "__main__":
    sys.exit(main())
