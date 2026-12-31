"""Trusted server-side factory; never expose configuration to MCP callers."""
import os
from pathlib import Path
from .sandbox import BubblewrapBackend
from .artifacts import ArtifactStore
from .disk_guard import check_volume
from .resources import ResourceUnavailable

class BackendFactory:
    def __init__(self, *, artifact_directory, lock_directory, delegated_root, executable="/usr/bin/bwrap"):
        self.artifact_directory=Path(artifact_directory).resolve(strict=True)
        self.lock_directory=Path(lock_directory).resolve(strict=True)
        self.delegated_root=Path(delegated_root).resolve(strict=True)
        for path in (self.artifact_directory,self.lock_directory):
            if not path.is_dir() or path.stat().st_uid!=os.getuid() or path.stat().st_mode & 0o077:
                raise ResourceUnavailable("private server directory required")
        self.store=ArtifactStore(self.artifact_directory)
        self.executable=executable
    def __call__(self, principal, workspace_id, workspace):
        root=workspace.root
        for path in (self.artifact_directory,self.lock_directory,self.delegated_root):
            if path.is_relative_to(root) or root.is_relative_to(path):
                raise ResourceUnavailable("server state overlaps workspace")
        check_volume(root)
        return BubblewrapBackend(root,executable=self.executable,delegated_root=self.delegated_root,
                                 artifact_store=self.store,principal=principal,workspace_id=workspace_id,
                                 lock_directory=self.lock_directory, cache=workspace.cache, postgres=workspace.postgres, environment=workspace.environment, runtime_network=workspace.runtime_network)
