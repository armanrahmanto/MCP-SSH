"""STDIO entrypoint for an administrator-configured existing MCP tunnel."""
import argparse
import json
import os
import stat
from pathlib import Path

from .command_policy import CommandPolicy
from .registry import Workspace
from .service import create_server
from .trusted_remote import RemoteTarget


def load_server(path):
    path = Path(path).absolute()
    fd = os.open(path, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK)
    with os.fdopen(fd, "r", encoding="utf-8") as stream:
        info = os.fstat(stream.fileno())
        if not stat.S_ISREG(info.st_mode) or info.st_uid not in (0, os.getuid()) or info.st_mode & 0o022:
            raise PermissionError("trusted host configuration required")
        config = json.load(stream)
    principal = config["principal"]
    if not isinstance(principal, str) or not principal:
        raise ValueError("principal required")
    workspaces = {}
    for name, item in config["workspaces"].items():
        root = Path(item["root"]).resolve(strict=True)
        if path.resolve().is_relative_to(root):
            raise ValueError("host configuration overlaps workspace")
        policy = CommandPolicy(frozenset(item["groups"]), frozenset(item["executables"]))
        workspaces[name] = Workspace(root, frozenset({principal}), policy)
    if not workspaces:
        raise ValueError("workspace required")
    profiles = config.get("profiles", {})
    if not profiles.keys() <= workspaces.keys():
        raise ValueError("unknown profile workspace")
    targets = {name: RemoteTarget(**target) for name, target in config.get("remote_targets", {}).items()}
    return create_server(principal, workspaces, profiles, config["state_directory"],
                         config["delegated_root"], remote_targets=targets or None)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("config", help="trusted host JSON configuration")
    args = parser.parse_args()
    load_server(args.config).run(transport="stdio")


if __name__ == "__main__":
    main()
