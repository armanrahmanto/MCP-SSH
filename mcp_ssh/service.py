"""Core composition for a trusted, single-principal MCP transport."""
import os
from pathlib import Path

from .registry import Registry
from .replay import ReplayLedger
from .provision import BackendFactory
from .context import ContextService
from .dispatcher import Dispatcher
from .changes import ChangeService
from .router import Router, build_mcp
from .git_service import GitService


def compose(workspaces, profiles, state_directory, delegated_root, *, git_adapter_factory=None, validated=None):
    if os.getuid() == 0:
        raise PermissionError("non-root service required")
    registry = Registry(workspaces)
    state = Path(state_directory).resolve(strict=True)
    delegated = Path(delegated_root).resolve(strict=True)
    if not state.is_dir() or state.stat().st_uid != os.getuid() or state.stat().st_mode & 0o077:
        raise PermissionError("private state directory required")
    for key, workspace in workspaces.items():
        root = workspace.root.resolve(strict=True)
        for path in (state, delegated):
            if path.is_relative_to(root) or root.is_relative_to(path):
                raise ValueError("workspace overlaps service state")
    for name in ("locks", "ledger", "artifacts"):
        path = state / name
        path.mkdir(mode=0o700, exist_ok=True)
        if path.is_symlink() or not path.is_dir() or path.stat().st_uid != os.getuid() or path.stat().st_mode & 0o077:
            raise PermissionError("private state subdirectory required")
    locks = state / "locks"
    ledger = ReplayLedger(state / "ledger")
    backend = BackendFactory(artifact_directory=state / "artifacts",
                             lock_directory=locks, delegated_root=delegated)
    if (git_adapter_factory is None) != (validated is None):
        raise ValueError("Git requires both trusted adapter and validation evidence")
    git = None
    if git_adapter_factory is not None:
        git = GitService(registry, ledger, locks, git_adapter_factory, validated)
    return Router(ContextService(registry, locks),
                  Dispatcher(registry, ledger, locks, backend),
                  ChangeService(registry, ledger, locks, backend, profiles), git=git)


def create_server(principal, workspaces, profiles, state_directory, delegated_root, *, git_adapter_factory=None, validated=None):
    """Principal and workspace configuration must come from trusted host."""
    if not principal:
        raise ValueError("authenticated principal required")
    return build_mcp(compose(workspaces, profiles, state_directory, delegated_root,
                             git_adapter_factory=git_adapter_factory, validated=validated), principal)
