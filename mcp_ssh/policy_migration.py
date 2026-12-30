"""Read-only migration preview. No configuration or approval writes."""
import sqlite3
from contextlib import closing
from pathlib import Path
import hashlib

from .command_policy import CommandPolicy, GlobalCommandPolicy, GROUPS
from .replay import canonical


def _static(policy):
    if not policy.groups <= GROUPS.keys():
        return set()
    return set().union(*(GROUPS[g] for g in policy.groups)) & policy.executables


def preview(config):
    workspaces = config["workspaces"]
    legacy = {name: CommandPolicy(frozenset(item.get("groups", [])),
                                  frozenset(item.get("executables", [])))
              for name, item in workspaces.items()}
    candidates = set().union(*(_static(p) - {"git"} for p in legacy.values()))
    groups = sorted(g for g, commands in GROUPS.items() if g != "git_read" and commands & candidates)
    proposal = {"revision": "initial-review-required", "groups": groups, "executables": sorted(candidates)}
    selected = config.get("global_command_policy", proposal)
    policy = GlobalCommandPolicy.from_config(selected)
    epoch = config.get("command_approval_epoch")
    dbpath = Path(config["state_directory"]) / "ledger" / "replay.sqlite3"
    rows = {}
    grants_status = "disabled" if epoch is None else "ledger_missing"
    if epoch is not None and dbpath.is_file():
        try:
            with closing(sqlite3.connect(dbpath.resolve().as_uri() + "?mode=ro", uri=True, timeout=5)) as db:
                for name, old in legacy.items():
                    root = Path(workspaces[name]["root"]).resolve(strict=True)
                    scope = hashlib.sha256(canonical([epoch, config["principal"], name, str(root),
                        sorted(old.groups), sorted(old.executables)]).encode()).hexdigest()
                    rows[name] = sorted(row[0] for row in db.execute(
                        "SELECT command FROM command_approvals WHERE scope=?", (scope,)))
            grants_status = "read"
        except (OSError, sqlite3.Error):
            rows.clear()
            grants_status = "unavailable"
    matrix = {}
    for name, old in legacy.items():
        before, after = _static(old), _static(policy.for_workspace(old))
        matrix[name] = {"legacy_static": sorted(before), "global_static": sorted(after),
                        "added_static": sorted(after - before), "removed_static": sorted(before - after),
                        "unresolved_legacy_names": sorted(old.executables - before),
                        "unknown_legacy_groups": sorted(old.groups - GROUPS.keys()),
                        "legacy_grants_not_migrated": rows.get(name)}
    return {"activation": False, "owner_review_required": True, "legacy_grants_status": grants_status,
            "proposed_global_command_policy": selected, "workspaces": matrix}
