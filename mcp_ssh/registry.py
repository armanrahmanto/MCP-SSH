"""Trusted configuration; identity comes from transport, never request payload."""
from dataclasses import dataclass
from pathlib import Path
from .command_policy import CommandPolicy
from .postgres import PostgresAccess, validate_postgres
from .environment import EnvironmentProfile
from .runtime_network import RuntimeNetwork
from .replay import canonical
import hashlib

@dataclass(frozen=True)
class Workspace:
    root: Path
    principals: frozenset[str]
    policy: CommandPolicy
    cache: Path | None = None
    postgres: PostgresAccess | None = None
    environment: EnvironmentProfile | None = None
    runtime_network: RuntimeNetwork | None = None

    def context_identity(self):
        fields = [str(self.root), str(self.cache),
            self.environment.revision if self.environment else None,
            sorted(self.policy.groups), sorted(self.policy.executables),
            repr(self.postgres)]
        if self.runtime_network is not None:
            fields.append([self.runtime_network.revision, self.runtime_network.hosts])
        return hashlib.sha256(canonical(fields).encode()).hexdigest()

class Registry:
    def __init__(self, workspaces):
        self._entries = {}
        for key, item in workspaces.items():
            root = item.root.resolve(strict=True)
            if not root.is_dir() or root == Path("/") or any(root.is_relative_to(w.root) or w.root.is_relative_to(root) for w in self._entries.values()):
                raise ValueError("invalid or overlapping workspace")
            self._entries[key] = Workspace(root, frozenset(item.principals), item.policy, item.cache, item.postgres, item.environment, item.runtime_network)

        validate_postgres(self._entries)

    def authorize(self, principal, workspace):
        item = self._entries.get(workspace)
        if not principal or item is None or principal not in item.principals:
            raise PermissionError("workspace access denied")
        return item
