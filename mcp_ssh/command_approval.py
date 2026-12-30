"""Exact execute-only permissions, granted through an owner-trusted MCP client."""
import hashlib
import sqlite3
from pydantic import BaseModel, Field
from mcp import types
from mcp.shared.exceptions import McpError
from .command_policy import available_for_approval
from .replay import canonical
from .contracts import validate_request
from .response_data import validate_action_response


class Approval(BaseModel):
    allow: bool = Field(description="Allow these commands in the scope described above")


class CommandApproval:
    def __init__(self, registry, ledger, epoch=None, global_policy=None):
        self.registry, self.ledger, self.epoch = registry, ledger, epoch
        self.global_policy = global_policy

    def scope(self, principal, alias, workspace):
        # New scope namespace never imports old workspace-bound grants.
        if self.global_policy is not None:
            policy = self.global_policy.policy
            return hashlib.sha256(canonical(["global-v1", self.epoch, principal,
                self.global_policy.revision, sorted(policy.groups), sorted(policy.executables)]).encode()).hexdigest()
        # Changes in owner policy or epoch invalidate prior grants.
        return hashlib.sha256(canonical([self.epoch, principal, alias, str(workspace.root),
            sorted(workspace.policy.groups), sorted(workspace.policy.executables)]).encode()).hexdigest()

    def policy(self, principal, alias, workspace):
        if self.epoch is None:
            return workspace.policy
        return workspace.policy.with_approved(self.ledger.approved_commands(self.scope(principal, alias, workspace)))

    async def authorize(self, principal, request, ctx):
        validate_request("execute", request)
        result = dict(version="1.0", request_id=request["request_id"], status="denied", revision=None,
                      summary="USER_APPROVAL_UNAVAILABLE", diagnostics=[], artifacts=[], truncated=False,
                      next_action=None, data={}, cursor=None)
        alias, commands = request["workspace_id"], request["payload"]["commands"]
        try:
            workspace = self.registry.authorize(principal, alias)
        except PermissionError:
            result["summary"] = "DENIED"
            return result
        if self.epoch is None:
            return result
        if not all(available_for_approval(c) for c in commands):
            result["summary"] = "COMMAND_NOT_APPROVABLE_OR_INSTALLED"
            return result
        try:
            scope = self.scope(principal, alias, workspace)
            missing = sorted(set(commands) - self.ledger.approved_commands(scope))
            if missing:
                if not ctx.session.check_client_capability(types.ClientCapabilities(
                        elicitation=types.ElicitationCapability(form=types.FormElicitationCapability()))):
                    return result
                answer = await ctx.elicit(
                    message=f"Allow {', '.join(missing)} for future execute calls " +
                            ("in all authorized isolated workspaces (server-global)? " if self.global_policy is not None
                             else f"in workspace {alias}? ") +
                            "These commands may read or modify files within the authorized isolated workspace. "
                            "The permission persists until the owner changes the approval epoch. "
                            "No host access, Git publication, or network permission is granted.",
                    schema=Approval)
                if answer.action != "accept" or answer.data is None or not answer.data.allow:
                    result["summary"] = "USER_APPROVAL_DECLINED"
                    return result
                self.ledger.approve_commands(scope, missing)
            result.update(status="ok", summary="COMMANDS_APPROVED", data={"commands": sorted(set(commands))})
        except (OSError, sqlite3.Error, RuntimeError, ValueError, McpError):
            result.update(status="failed", summary="USER_APPROVAL_UNAVAILABLE")
        validate_action_response("execute", "authorize", result)
        return result
