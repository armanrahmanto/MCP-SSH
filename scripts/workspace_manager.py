#!/usr/bin/env python3
"""Owner-only workspace manager for the installed MCP-SSH v2 host."""
import argparse
import configparser
import fcntl
import json
import os
from pathlib import Path
import re
import shutil
import subprocess
import tempfile

BASE = Path("/var/lib/mcp-ssh-v2-stage")
RELEASE = Path("/opt/mcp-ssh-v2-stage")
CONFIG = RELEASE / "mcp-tunnel.json"
SERVICE = "mcp-tunnel.service"
USER = "mcpdev"
SSH_KEY = Path("/home/mcpdev/.ssh/id_github_workspace")
SSH_HOSTS = Path("/home/mcpdev/.ssh/known_hosts")
UNITS = Path("/etc/systemd/system")
PROTECTED = {"state", "pilot", "mcp-ssh"}


def run(*args, capture=False, cwd=None, check=True):
    return subprocess.run([str(a) for a in args], text=True, check=check,
                          stdout=subprocess.PIPE if capture else None, cwd=cwd)


def output(*args):
    return run(*args, capture=True).stdout.strip()


def git(*args, capture=False):
    return run("runuser", "-u", USER, "--", "env", "GIT_TERMINAL_PROMPT=0",
               "GIT_SSH_COMMAND=ssh -o BatchMode=yes -o StrictHostKeyChecking=yes",
               "git", "-c", "core.hooksPath=/dev/null", *args, capture=capture, cwd="/home/mcpdev")


def git_text(*args):
    return git(*args, capture=True).stdout.strip()


def fail(message):
    raise ValueError(message)


def workspace_id(value):
    if not re.fullmatch(r"[a-z][a-z0-9-]{0,47}", value) or value == "state":
        fail("Invalid or reserved workspace ID")
    return value


def repo_urls(repo):
    if not re.fullmatch(r"[A-Za-z0-9_.-]+/[A-Za-z0-9_.-]+", repo):
        fail("Use GitHub OWNER/REPOSITORY")
    return [f"git@github.com:{repo}.git", f"https://github.com/{repo}.git"]


def identity(root, repo, branch=None):
    remote = git_text("-C", root, "config", "--local", "--get", "remote.origin.url")
    urls = repo_urls(repo)
    if remote.removesuffix(".git").lower() not in {
        u.removesuffix(".git").lower() for u in urls + [f"ssh://git@github.com/{repo}.git"]
    }:
        fail(f"Existing checkout is not {repo}; nothing overwritten")
    if branch and git_text("-C", root, "symbolic-ref", "--short", "HEAD") != branch:
        fail(f"Existing checkout is not on {branch}; nothing overwritten")
    return remote


def clean(root):
    if git_text("-C", root, "status", "--porcelain", "--untracked-files=all"):
        fail("Workspace has local changes; commit or save them before retrying")


def paths(key):
    root = BASE / key
    unit = output("systemd-escape", "--path", "--suffix=mount", root)
    return root, BASE / f"{key}.img", UNITS / unit, UNITS / f"{SERVICE}.d/91-workspace-{key}.conf"


def mounted(root):
    return run("mountpoint", "-q", root, check=False).returncode == 0


def verify_mount(root, image):
    if root.is_symlink() or image.is_symlink() or not image.is_file() or image.stat().st_uid != 0:
        fail("Expected administrator-owned image and dedicated mount")
    if not mounted(root):
        fail("Workspace volume is not mounted")
    device = output("findmnt", "-n", "-o", "SOURCE", "--mountpoint", root)
    if output("losetup", "-n", "-O", "BACK-FILE", device) != str(image):
        fail("Unexpected mount backing image")
    run("runuser", "-u", USER, "--", "/home/mcpdev/.venv/bin/python3", "-B", "-c",
        "from pathlib import Path; from mcp_ssh.disk_guard import check_volume; "
        "import sys; check_volume(Path(sys.argv[1]))", root, cwd=RELEASE)


def unit_text(root, image):
    return (f"[Unit]\nDescription=MCP SSH workspace {root.name}\n"
            f"[Mount]\nWhat={image}\nWhere={root}\nType=ext4\nOptions=loop,nodev,nosuid\n"
            "[Install]\nWantedBy=local-fs.target\n")


def volume(root, image, unit, size):
    if root.is_symlink() or image.is_symlink():
        fail("Unexpected symlink in workspace path")
    if not image.exists():
        if root.exists():
            fail("Existing directory has no managed image; not replaced")
        if shutil.disk_usage(BASE).free < (size + 512) * 1024**2:
            fail("Insufficient host disk space")
        with image.open("xb"):
            pass
        run("fallocate", "-l", f"{size}M", image)
        run("mkfs.ext4", "-q", "-F", "-E", "nodiscard", image)
        root.mkdir()
    if not image.is_file() or image.stat().st_uid != 0:
        fail("Expected root-owned volume image")
    if not mounted(root):
        root.mkdir(exist_ok=True)
        if any(root.iterdir()):
            fail("Unmounted mountpoint is not empty")
        run("mount", "-o", "loop,nodev,nosuid", image, root)
    verify_mount(root, image)
    lost = root / "lost+found"
    if lost.is_dir() and not lost.is_symlink() and not any(lost.iterdir()):
        lost.rmdir()
    shutil.chown(root, USER, USER)
    root.chmod(0o700)
    if not unit.exists():
        with unit.open("x") as f:
            f.write(unit_text(root, image))
        unit.chmod(0o644)
    if unit.is_symlink() or unit.stat().st_uid != 0:
        fail("Unexpected mount unit")
    ini = configparser.ConfigParser(interpolation=None)
    ini.read(unit)
    if ini["Mount"]["What"] != str(image) or ini["Mount"]["Where"] != str(root):
        fail("Existing mount unit points elsewhere")
    run("systemctl", "daemon-reload")
    run("systemctl", "enable", unit.name)


def save_config(config):
    stat = CONFIG.stat()
    with tempfile.NamedTemporaryFile(mode="w", dir=CONFIG.parent, delete=False) as f:
        temp = Path(f.name)
        json.dump(config, f, indent=2)
        f.write("\n")
        os.fchown(f.fileno(), stat.st_uid, stat.st_gid)
        os.fchmod(f.fileno(), stat.st_mode & 0o777)
    os.replace(temp, CONFIG)


def activate(config, drop, text):
    if drop.is_symlink():
        fail("Unexpected service drop-in symlink")
    backup = Path(tempfile.mkdtemp(prefix="mcp-ssh-workspace-", dir="/root"))
    shutil.copy2(CONFIG, backup / "config.json")
    old = drop.read_bytes() if drop.exists() else None
    if old is not None:
        (backup / "drop-in.conf").write_bytes(old)
    try:
        if text is None:
            drop.unlink(missing_ok=True)
        else:
            drop.parent.mkdir(exist_ok=True)
            drop.write_text(text)
            drop.chmod(0o644)
        save_config(config)
        run("systemctl", "daemon-reload")
        run("systemctl", "restart", SERVICE)
        run("systemctl", "is-active", "--quiet", SERVICE)
    except Exception:
        shutil.copy2(backup / "config.json", CONFIG)
        if old is None:
            drop.unlink(missing_ok=True)
        else:
            drop.write_bytes(old)
            drop.chmod(0o644)
        run("systemctl", "daemon-reload")
        run("systemctl", "restart", SERVICE)
        raise
    finally:
        print(f"Configuration backup: {backup}")


def remote_ref(repo, branch):
    for url in repo_urls(repo):
        try:
            git("ls-remote", "--exit-code", url, f"refs/heads/{branch}", capture=True)
            return url
        except subprocess.CalledProcessError:
            continue
    fail("GitHub access unavailable for mcpdev. Configure read access once, or use --source with a fetched checkout.")


def approved_target(repo, branch):
    """Use the already provisioned GitHub identity, never copy credentials."""
    urls=repo_urls(repo)
    if SSH_KEY.is_file() and SSH_HOSTS.is_file():
        ssh=(f"/usr/bin/ssh -F /dev/null -o BatchMode=yes -o IdentitiesOnly=yes "
             f"-o IdentityAgent=none -o StrictHostKeyChecking=yes -o GlobalKnownHostsFile=/dev/null "
             f"-o UserKnownHostsFile={SSH_HOSTS} -i {SSH_KEY}")
        url=f"ssh://git@github.com/{repo}.git"
        try:
            run("runuser","-u",USER,"--","env","-i","PATH=/usr/bin:/bin","HOME=/home/mcpdev","GIT_TERMINAL_PROMPT=0","GIT_CONFIG_NOSYSTEM=1",
                "GIT_CONFIG_GLOBAL=/dev/null",f"GIT_SSH_COMMAND={ssh}",
                "/usr/bin/git","ls-remote","--exit-code","--refs",url,f"refs/heads/{branch}",capture=True,cwd="/home/mcpdev")
            return dict(url=url,branch=branch,ssh_identity=str(SSH_KEY),ssh_known_hosts=str(SSH_HOSTS),allow_push=False)
        except subprocess.CalledProcessError:
            pass
    try:
        run("runuser","-u",USER,"--","env","-i","PATH=/usr/bin:/bin","HOME=/home/mcpdev","GIT_TERMINAL_PROMPT=0","GIT_CONFIG_NOSYSTEM=1",
            "GIT_CONFIG_GLOBAL=/dev/null","/usr/bin/git","-c","credential.helper=","ls-remote",
            "--exit-code","--refs",urls[1],f"refs/heads/{branch}",capture=True,cwd="/home/mcpdev")
        return dict(url=urls[1],branch=branch,allow_push=False)
    except subprocess.CalledProcessError:
        return None


def enable_git(config, key, repo, branch):
    root,image,_,drop=registered(config,key)
    verify_mount(root,image)
    # Repository and base branch are supplied by the owner, not trusted from the mutable checkout.
    identity(root,repo)
    git("check-ref-format","--branch",branch,capture=True)
    target=approved_target(repo,branch)
    if target is None:
        fail("No verified GitHub read access for existing identity; workspace unchanged")
    previous=config.get("remote_targets",{}).get(key)
    if previous==target:
        print(f"Already enabled: {key} ({branch})")
        return
    if previous and previous.get("allow_push",True):
        fail("Existing publication authorization must be changed explicitly by owner")
    config.setdefault("remote_targets",{})[key]=target
    activate(config,drop,drop.read_text() if drop.exists() else None)
    print(f"Git sync enabled: {key} ({branch}); GitHub connector remains publication authority")


def add(config, args):
    key = workspace_id(args.id or args.repo.split("/")[-1].lower())
    repo_urls(args.repo)
    if key in PROTECTED:
        fail("Reserved baseline workspace")
    if not 256 <= args.size <= 2048:
        fail("Volume size must be 256–2048 MiB")
    if args.branch.startswith("-"):
        fail("Invalid branch")
    git("check-ref-format", "--branch", args.branch, capture=True)
    root, image, unit, drop = paths(key)
    if key in config["workspaces"]:
        if config["workspaces"][key]["root"] != str(root):
            fail("Workspace ID already used elsewhere")
        verify_mount(root, image)
        identity(root, args.repo)
        print(f"Already registered: {key}")
        return
    if root.is_dir() and mounted(root) and (root / ".git").is_dir():
        verify_mount(root, image)
        identity(root, args.repo, args.branch)
        clean(root)
        volume(root, image, unit, args.size)
    else:
        source = None
        if args.source:
            source = Path(args.source).resolve(strict=True)
            identity(source, args.repo)
            ref = f"refs/remotes/origin/{args.branch}"
            git_text("-C", source, "rev-parse", "--verify", ref)
            url = repo_urls(args.repo)[0]
        else:
            url = remote_ref(args.repo, args.branch)
        volume(root, image, unit, args.size)
        if any(root.iterdir()):
            fail("Existing workspace is not empty; inspect it, no overwrite")
        if source:
            git("-C", root, "init", "-q", "-b", args.branch)
            git("-C", root, "fetch", "--no-tags", source, ref)
            git("-C", root, "checkout", "-B", args.branch, "FETCH_HEAD")
            git("-C", root, "remote", "add", "origin", url)
        else:
            git("clone", "--single-branch", "--branch", args.branch, "--", url, root)
    verify_mount(root, image)
    for name in ("AGENTS.md", "PROJECT_STATE.md"):
        if not (root / name).is_file():
            print(f"Note: {name} is absent (optional)")
    config["workspaces"][key] = {
        "root": str(root), "groups": ["python", "inspection", "git_read"],
        "executables": ["python", "python3", "ls", "cat", "rg", "git"]}
    config.setdefault("profiles", {})[key] = {}
    target=approved_target(args.repo,args.branch)
    if target:
        config.setdefault("remote_targets",{})[key]=target
    else:
        print("Note: Git sync not enabled; verify GitHub access using workspace enable-git.")
    activate(config, drop, f"[Service]\nRequiresMountsFor={root}\n")
    print(f"Registered: {key} — {git_text('-C', root, 'rev-parse', '--short', 'HEAD')}")


def registered(config, key):
    workspace_id(key)
    root, image, unit, drop = paths(key)
    if config["workspaces"].get(key, {}).get("root") != str(root):
        fail("Not a registered managed workspace")
    return root, image, unit, drop


def sync(config, key):
    root, image, _, _ = registered(config, key)
    verify_mount(root, image)
    # Stop the tunnel while changing Git/worktree, not other VPS services.
    run("systemctl", "stop", SERVICE)
    try:
        clean(root)
        branch = git_text("-C", root, "symbolic-ref", "--short", "HEAD")
        remote = git_text("-C", root, "config", "--local", "--get", "remote.origin.url")
        match = re.fullmatch(r"(?:https://github\.com/|git@github\.com:|ssh://git@github\.com/)([A-Za-z0-9_.-]+/[A-Za-z0-9_.-]+)", remote)
        if not match:
            fail("Expected a GitHub origin")
        repo = match[1].removesuffix(".git")
        url = remote_ref(repo, branch)
        git("-C", root, "fetch", "--no-tags", url, f"refs/heads/{branch}")
        git("-C", root, "merge", "--ff-only", "FETCH_HEAD")
        print(f"Synced: {key} — {git_text('-C', root, 'rev-parse', '--short', 'HEAD')}")
    finally:
        run("systemctl", "start", SERVICE)


def manage_validation_profile(config, args):
    _, _, _, drop = registered(config, args.id)
    profiles = config.setdefault("profiles", {}).setdefault(args.id, {})
    defaults = config.setdefault("default_validation_profiles", {})
    if args.operation == "list":
        print(json.dumps({"profiles": sorted(profiles), "default": defaults.get(args.id)}))
        return
    name = args.name
    if not name or not re.fullmatch(r"[A-Za-z0-9][A-Za-z0-9_.-]{0,127}", name):
        fail("Invalid validation profile name")
    if args.operation == "set":
        if not args.steps_json:
            fail("Missing --steps-json")
        steps = json.loads(args.steps_json)
        if not isinstance(steps, list) or not 1 <= len(steps) <= 20:
            fail("Invalid validation steps")
        for step in steps:
            if not isinstance(step, dict) or set(step) - {"argv", "cwd", "timeout_s"}:
                fail("Invalid validation step")
            argv = step.get("argv")
            if not isinstance(argv, list) or not 1 <= len(argv) <= 128 or any(not isinstance(v, str) or not v or "\x00" in v for v in argv):
                fail("Invalid validation argv")
            if not re.fullmatch(r"[a-z][a-z0-9+_-]*", argv[0]):
                fail("Invalid validation command")
            cwd = step.get("cwd", ".")
            if not isinstance(cwd, str) or not cwd or Path(cwd).is_absolute() or ".." in Path(cwd).parts or "\\" in cwd:
                fail("Invalid validation cwd")
            timeout = step.get("timeout_s", 60)
            if type(timeout) is not int or not 1 <= timeout <= 300:
                fail("Invalid validation timeout")
        from mcp_ssh.command_policy import CommandPolicy, GlobalCommandPolicy
        item = config["workspaces"][args.id]
        policy = CommandPolicy(frozenset(item.get("groups", [])), frozenset(item.get("executables", [])))
        if "global_command_policy" in config:
            policy = GlobalCommandPolicy.from_config(config["global_command_policy"]).for_workspace(policy)
        for step in steps:
            policy.check(step["argv"])
        profiles[name] = steps
    elif name not in profiles:
        fail("Unknown validation profile")
    elif args.operation == "default":
        defaults[args.id] = name
    else:
        if defaults.get(args.id) == name:
            fail("Cannot remove default validation profile")
        del profiles[name]
    if drop.is_symlink() or not drop.is_file():
        fail("Missing or unsafe workspace service configuration")
    activate(config, drop, drop.read_text())


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    sub = parser.add_subparsers(dest="action", required=True)
    add_p = sub.add_parser("add")
    add_p.add_argument("repo", metavar="OWNER/REPO")
    add_p.add_argument("branch", nargs="?", default="main")
    add_p.add_argument("--id")
    add_p.add_argument("--size", type=int, default=1024, metavar="MiB")
    add_p.add_argument("--source", help="existing local Git checkout with fetched origin branch")
    sub.add_parser("list")
    for name in ("status", "sync", "remove"):
        sub.add_parser(name).add_argument("id")
    ensure=sub.add_parser("ensure")
    ensure.add_argument("id")
    ensure.add_argument("repo")
    ensure.add_argument("branch")
    ensure.add_argument("--size",type=int,default=1024)
    enable=sub.add_parser("enable-git")
    enable.add_argument("id")
    enable.add_argument("repo",metavar="OWNER/REPO")
    enable.add_argument("branch")
    profile = sub.add_parser("validation-profile")
    profile.add_argument("id")
    profile.add_argument("operation", choices=("list", "set", "default", "remove"))
    profile.add_argument("name", nargs="?")
    profile.add_argument("--steps-json")
    args = parser.parse_args()
    if os.geteuid() != 0:
        fail("Run workspace as root")
    os.umask(0o077)
    if CONFIG.is_symlink() or CONFIG.stat().st_uid != 0 or CONFIG.stat().st_mode & 0o022:
        fail("Expected trusted host configuration")
    with open("/run/lock/mcp-ssh-register.lock", "a") as lock:
        fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
        config = json.loads(CONFIG.read_text())
        if args.action == "list":
            for key, item in sorted(config["workspaces"].items()):
                print(f"{key}\t{item['root']}")
        elif args.action == "status":
            root, image, _, _ = registered(config, args.id)
            verify_mount(root, image)
            print(f"{args.id}: registered, mounted; free {shutil.disk_usage(root).free // 1024**2} MiB")
            if (root / ".git").is_dir():
                git("-C", root, "status", "--short", "--branch")
        else:
            run("systemctl", "is-active", "--quiet", SERVICE)
            if output("systemctl", "show", "-p", "User", "--value", SERVICE) != USER:
                fail("Unexpected service user")
            if args.action == "add":
                add(config, args)
            elif args.action == "sync":
                sync(config, args.id)
            elif args.action == "ensure":
                if args.id in PROTECTED:
                    fail("Reserved baseline workspace")
                if args.id not in config["workspaces"]:
                    args.source = None
                    add(config,args)
                else:
                    existing=config.get("remote_targets",{}).get(args.id)
                    if existing and (existing.get("branch") != args.branch or existing.get("allow_push",True) or
                            existing.get("url","").removesuffix(".git").lower() not in {
                                url.removesuffix(".git").lower() for url in repo_urls(args.repo)+[f"ssh://git@github.com/{args.repo}.git"]}):
                        fail("Existing Git authorization differs; owner must resolve")
                    enable_git(config,args.id,args.repo,args.branch)
                target=config.get("remote_targets",{}).get(args.id,{})
                if target.get("branch") != args.branch or target.get("allow_push",True):
                    fail("Workspace registered but pull-only Git access not verified; retry after authentication")
            elif args.action == "validation-profile":
                manage_validation_profile(config, args)
            elif args.action == "enable-git":
                enable_git(config,args.id,args.repo,args.branch)
            else:
                if args.id in PROTECTED:
                    fail("Baseline workspace cannot be removed")
                root, _, _, drop = registered(config, args.id)
                del config["workspaces"][args.id]
                config.get("profiles", {}).pop(args.id, None)
                config.get("default_validation_profiles", {}).pop(args.id, None)
                config.get("remote_targets", {}).pop(args.id, None)
                activate(config, drop, None)
                print(f"Access removed: {args.id}. Data and volume retained at {root}")


if __name__ == "__main__":
    try:
        main()
    except (OSError, ValueError, KeyError, subprocess.CalledProcessError) as exc:
        raise SystemExit(f"Workspace: {exc}")

