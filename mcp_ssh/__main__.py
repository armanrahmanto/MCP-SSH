"""STDIO entrypoint for an administrator-configured existing MCP tunnel."""
import argparse
import json
import os
import stat
from pathlib import Path

from .command_policy import CommandPolicy, GlobalCommandPolicy
from .delegation import prepare_service_cgroup
from .disk_guard import check_volume
from .registry import Workspace
from .postgres import PostgresAccess
from .environment import EnvironmentProfile
from .runtime_network import RuntimeNetwork
from .service import create_server
from .trusted_remote import RemoteTarget


def read_host_config(path):
    path = Path(path).absolute()
    fd = os.open(path, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK)
    with os.fdopen(fd, "r", encoding="utf-8") as stream:
        info = os.fstat(stream.fileno())
        if not stat.S_ISREG(info.st_mode) or info.st_uid not in (0, os.getuid()) or info.st_mode & 0o022:
            raise PermissionError("trusted host configuration required")
        config = json.load(stream)
    return config, info


def load_server(path, *, prepare_delegation=False):
    path = Path(path).absolute()
    config, info = read_host_config(path)
    global_policy = None
    if "global_command_policy" in config:
        if info.st_uid != 0:
            raise PermissionError("root-owned global command policy required")
        global_policy = GlobalCommandPolicy.from_config(config["global_command_policy"])
    network_policy = config.get("network_access")
    if "network_access" in config and (info.st_uid != 0 or not isinstance(network_policy, dict)):
        raise PermissionError("root-owned network access policy required")
    epoch = config.get("command_approval_epoch")
    if epoch is not None and (info.st_uid != 0 or not isinstance(epoch,str) or not 1 <= len(epoch) <= 128):
        raise PermissionError("owner-controlled approval epoch required")
    principal = config["principal"]
    if not isinstance(principal, str) or not principal:
        raise ValueError("principal required")
    host = None
    if "host_diagnostics" in config:
        if info.st_uid != 0:
            raise PermissionError("root-owned host diagnostics policy required")
        from .host import HostDiagnostics
        host = HostDiagnostics(principal, config["host_diagnostics"])
    workspaces = {}
    for name, item in config["workspaces"].items():
        root = Path(item["root"]).resolve(strict=True)
        if path.resolve().is_relative_to(root):
            raise ValueError("host configuration overlaps workspace")
        if global_policy is None:
            policy = CommandPolicy(frozenset(item["groups"]), frozenset(item["executables"]))
        else:
            legacy = CommandPolicy(frozenset(item.get("groups", [])), frozenset(item.get("executables", [])))
            policy = global_policy.for_workspace(legacy)
        cache = item.get("cache")
        if cache is not None and info.st_uid != 0:
            raise PermissionError("root-owned cache configuration required")
        postgres = item.get("postgres")
        if postgres is not None:
            if info.st_uid != 0:
                raise PermissionError("root-owned PostgreSQL configuration required")
            postgres = PostgresAccess.from_config(name, postgres)
        environment = None
        if "environment" in item:
            if info.st_uid != 0 or cache is None:
                raise PermissionError("root-owned environment and private cache required")
            environment = EnvironmentProfile.from_config(item["environment"])
        runtime_network = None
        if "runtime_network" in item:
            if info.st_uid != 0:
                raise PermissionError("root-owned runtime network policy required")
            runtime_network = RuntimeNetwork.from_config(item["runtime_network"])
        workspaces[name] = Workspace(root, frozenset({principal}), policy,
                                     Path(cache) if cache is not None else None, postgres, environment, runtime_network)
    if not workspaces:
        raise ValueError("workspace required")
    profiles = config.get("profiles", {})
    if not profiles.keys() <= workspaces.keys():
        raise ValueError("unknown profile workspace")
    targets = {name: RemoteTarget(**target) for name, target in config.get("remote_targets", {}).items()}
    delegated = config["delegated_root"]
    if prepare_delegation:
        for workspace in workspaces.values():
            check_volume(workspace.root)
        delegated = prepare_service_cgroup(delegated)
    return create_server(principal, workspaces, profiles, config["state_directory"],
                         delegated, remote_targets=targets or None, command_approval_epoch=epoch, global_command_policy=global_policy, host=host, network_policy=network_policy, default_validation_profiles=config.get("default_validation_profiles", {}))


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("config", help="trusted host JSON configuration")
    parser.add_argument("--prepare-delegation", action="store_true", help="prepare steps under the delegated service")
    parser.add_argument("--preview-global-policy", action="store_true", help="read-only migration report; no activation")
    args = parser.parse_args()
    if args.preview_global_policy:
        from .policy_migration import preview
        config, _ = read_host_config(args.config)
        print(json.dumps(preview(config), indent=2, sort_keys=True))
        return
    load_server(args.config, prepare_delegation=args.prepare_delegation).run(transport="stdio")


if __name__ == "__main__":
    main()

