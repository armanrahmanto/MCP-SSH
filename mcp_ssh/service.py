"""Core composition for a trusted, single-principal MCP transport."""
import os
import hashlib
from .replay import canonical
from pathlib import Path

from .registry import Registry
from .replay import ReplayLedger
from .provision import BackendFactory
from .context import ContextService
from .dispatcher import Dispatcher
from .changes import ChangeService
from .router import Router, build_mcp
from .workspace_admin import WorkspaceAdmin
from .command_approval import CommandApproval
from .git_service import GitService
from .git_adapter import GitAdapter
from .trusted_remote import remote_adapter_factory
from .jobs import JobService
from .checkpoints import CheckpointService


def compose(workspaces, profiles, state_directory, delegated_root, *, git_adapter_factory=None, validated=None, remote_targets=None, memory_targets=None, command_approval_epoch=None, global_command_policy=None, host=None, network_policy=None, default_validation_profiles=None):
    if os.getuid() == 0:
        raise PermissionError("non-root service required")
    defaults = dict(default_validation_profiles or {})
    if any(name not in workspaces or profile not in profiles.get(name,{}) for name,profile in defaults.items()):
        raise ValueError("invalid default validation profile")
    registry = Registry(workspaces)
    network = None
    if network_policy is not None:
        from .network import NetworkAccess
        network = NetworkAccess(registry, workspaces, network_policy)
    state = Path(state_directory).resolve(strict=True)
    delegated = Path(delegated_root).resolve(strict=True)
    if not state.is_dir() or state.stat().st_uid != os.getuid() or state.stat().st_mode & 0o077:
        raise PermissionError("private state directory required")
    for key, workspace in workspaces.items():
        root = workspace.root.resolve(strict=True)
        for path in (state, delegated):
            if path.is_relative_to(root) or root.is_relative_to(path):
                raise ValueError("workspace overlaps service state")
    from .cache import validate_caches
    validate_caches(workspaces, (state, delegated))
    for workspace in workspaces.values():
        if workspace.environment is not None:
            workspace.environment.validate(workspace.cache)
    for name in ("locks", "ledger", "artifacts", "jobs"):
        path = state / name
        path.mkdir(mode=0o700, exist_ok=True)
        if path.is_symlink() or not path.is_dir() or path.stat().st_uid != os.getuid() or path.stat().st_mode & 0o077:
            raise PermissionError("private state subdirectory required")
    locks = state / "locks"
    ledger = ReplayLedger(state / "ledger", validation_contexts={
        name: hashlib.sha256(canonical([workspace.context_identity(), profiles.get(name,{})] + ([defaults[name]] if name in defaults else [])).encode()).hexdigest()
        for name, workspace in workspaces.items()}, required_profiles=defaults)
    backend = BackendFactory(artifact_directory=state / "artifacts",
                             lock_directory=locks, delegated_root=delegated)
    if remote_targets is not None:
        if git_adapter_factory is not None or not remote_targets.keys() <= workspaces.keys():
            raise ValueError("invalid remote configuration")
        git_adapter_factory = remote_adapter_factory(backend, remote_targets, state)
    if validated is not None and git_adapter_factory is None:
        raise ValueError("Git adapter required")
    if git_adapter_factory is None:
        git_adapter_factory = lambda principal, workspace_id, workspace: GitAdapter(backend(principal, workspace_id, workspace))
    approval = CommandApproval(registry, ledger, command_approval_epoch, global_command_policy)
    execution = Dispatcher(registry, ledger, locks, backend, approval)
    changes = ChangeService(registry, ledger, locks, backend, profiles, defaults=defaults)
    git = GitService(registry, ledger, locks, git_adapter_factory, validated or ledger.validated, changes=changes)
    jobs = JobService(registry, ledger, locks, state / "jobs", execution, changes, delegated_root=delegated)
    checkpoints = CheckpointService(registry, ledger, locks, memory_targets)
    return Router(ContextService(registry, locks, git_adapter_factory), execution, changes, git=git, jobs=jobs, checkpoints=checkpoints,
                  artifact_store=backend.store, registry=registry, workspace_admin=WorkspaceAdmin(), command_approval=approval, host=host, network=network)


def create_server(principal, workspaces, profiles, state_directory, delegated_root, *, git_adapter_factory=None, validated=None, remote_targets=None, memory_targets=None, command_approval_epoch=None, global_command_policy=None, host=None, network_policy=None, default_validation_profiles=None):
    """Principal and workspace configuration must come from trusted host."""
    if not principal:
        raise ValueError("authenticated principal required")
    return build_mcp(compose(workspaces, profiles, state_directory, delegated_root,
                             git_adapter_factory=git_adapter_factory, validated=validated,
                             remote_targets=remote_targets, memory_targets=memory_targets, command_approval_epoch=command_approval_epoch,
                             global_command_policy=global_command_policy, host=host, network_policy=network_policy, default_validation_profiles=default_validation_profiles), principal)

