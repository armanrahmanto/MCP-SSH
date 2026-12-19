"""Durable local progress and optional fenced MCP Memory synchronization."""
import asyncio
import hashlib
import json
import sqlite3
import uuid
from contextlib import closing
from dataclasses import dataclass
from pathlib import Path

from .contracts import ContractError, validate_request
from .disk_guard import execution_lock
from .replay import ReplayConflict, canonical
from .resources import ResourceUnavailable
from .response_data import validate_action_response
from .revision import snapshot

MAX_STATE_BYTES = 12000


@dataclass(frozen=True)
class MemoryTarget:
    """Host-bound project identity and session factory (initialized MCP session).

    The host must authenticate the session as the mapped project and agent;
    project/credentials/transport are never taken from tool arguments.
    """
    project: str
    session_factory: object

    def call(self, name, **arguments):
        async def invoke():
            async with self.session_factory() as session:
                response = await session.call_tool(name, arguments)
                if response.isError:
                    raise ValueError("Memory rejected request")
                result = getattr(response, "structuredContent", None)
                if result is None:
                    if len(response.content) != 1 or response.content[0].type != "text":
                        raise ValueError("Invalid Memory response")
                    raw = response.content[0].text
                    if len(raw.encode()) > 32768:
                        raise ValueError("Memory response too large")
                    result = json.loads(raw)
                    # Older FastMCP returns the bare tool return value.
                    return result["result"] if isinstance(result, dict) and set(result) == {"result"} else result
                if not isinstance(result, dict) or set(result) != {"result"}:
                    raise ValueError("Invalid Memory response")
                return result["result"]
        async def bounded():
            return await asyncio.wait_for(invoke(), timeout=10)
        return asyncio.run(bounded())


class CheckpointService:
    def __init__(self, registry, ledger, locks, targets=None):
        self.registry, self.ledger, self.locks = registry, ledger, Path(locks)
        self.targets = dict(targets or {})
        projects = {}
        for (principal, workspace), target in self.targets.items():
            registry.authorize(principal, workspace)
            if not isinstance(target, MemoryTarget) or not target.project.strip() or not callable(target.session_factory):
                raise ValueError("Invalid Memory target")
            if projects.setdefault(target.project, workspace) != workspace:
                raise ValueError("Memory project mapped to multiple workspaces")
        with closing(ledger.connect()) as db, db:
            db.execute("""CREATE TABLE IF NOT EXISTS checkpoints (
                id TEXT PRIMARY KEY, principal TEXT NOT NULL, workspace TEXT NOT NULL,
                task TEXT NOT NULL, revision TEXT NOT NULL, body TEXT NOT NULL,
                sync TEXT NOT NULL)""")

    @staticmethod
    def _response(req, status, revision=None, code=None, data=None):
        result = dict(version="1.0", request_id=req["request_id"], status=status,
                      revision=revision, summary=code or status, artifacts=[],
                      diagnostics=[dict(code=code, message=code, severity="error")] if code else [],
                      truncated=False, next_action=None, data=data or {}, cursor=None)
        validate_action_response("checkpoint", req["action"], result)
        return result

    def run(self, principal, tool, req):
        validate_request("checkpoint", req)
        try:
            workspace = self.registry.authorize(principal, req["workspace_id"])
        except PermissionError:
            return self._response(req, "denied", code="DENIED")
        target = self.targets.get((principal, req["workspace_id"]))
        try:
            if req["action"] == "load":
                return self._load(principal, req, target)
            lock = self.locks / hashlib.sha256(str(workspace.root).encode()).hexdigest()
            lock.mkdir(mode=0o700, exist_ok=True)
            with execution_lock(lock):
                return self._save(principal, req, workspace, target)
        except ReplayConflict:
            return self._response(req, "conflict", code="REPLAY_CONFLICT")
        except ResourceUnavailable:
            return self._response(req, "failed", code="RESOURCE_LIMIT")
        except (OSError, sqlite3.Error, ContractError):
            return self._response(req, "failed", code="INTERNAL")

    def _save(self, principal, req, workspace, target):
        previous = self.ledger.reserve(principal, "checkpoint", req)
        if previous is not None:
            return previous
        revision = snapshot(workspace.root)
        payload = dict(req["payload"])
        fence = payload.pop("fence", None)
        if revision != req["expected_revision"]:
            result = self._response(req, "conflict", revision, "STALE_REVISION")
        else:
            checkpoint_id = uuid.uuid4().hex
            state = dict(workspace=req["workspace_id"], revision=revision,
                         checkpoint_id=checkpoint_id, **payload)
            body = canonical(state)
            if len(body.encode()) > MAX_STATE_BYTES:
                result = self._response(req, "failed", revision, "CHECKPOINT_TOO_LARGE")
            else:
                result = self._persist(principal, req, target, fence, state, body)
        try:
            self.ledger.finish(principal, "checkpoint", req, result)
        except (OSError, sqlite3.Error, ReplayConflict, ValueError):
            # Local record may already exist; never repeat the remote mutation.
            return self._response(req, "partial" if result["data"] else "failed",
                                  revision, "RECONCILIATION_REQUIRED", result["data"])
        return result

    def _persist(self, principal, req, target, fence, state, body):
        checkpoint_id = state["checkpoint_id"]
        sync = "pending" if target and fence is not None else "failed" if fence is not None else "disabled"
        with closing(self.ledger.connect()) as db, db:
            db.execute("INSERT INTO checkpoints VALUES (?,?,?,?,?,?,?)",
                       (checkpoint_id, principal, state["workspace"], state["task"],
                        state["revision"], body, sync))
        if sync == "pending":
            try:
                seq = target.call("checkpoint_save", task=state["task"], fence=fence,
                                  event=checkpoint_id, state=body)
                if type(seq) is not int or seq < 1:
                    raise ValueError("Invalid Memory sequence")
                sync = "ok"
            except Exception:
                # Do not leak remote errors, credentials or private configuration.
                sync = "failed"
            try:
                with closing(self.ledger.connect()) as db, db:
                    db.execute("UPDATE checkpoints SET sync=? WHERE id=?", (sync, checkpoint_id))
            except sqlite3.Error:
                sync = "pending"
        return self._state_response(req, state, sync)

    def _state_response(self, req, state, sync):
        data = {k: state[k] for k in ("checkpoint_id", "milestone", "task", "next_action", "blockers", "evidence")}
        data["memory_sync"] = sync
        return self._response(req, "partial" if sync in ("pending", "failed") else "ok",
                              state["revision"], "MEMORY_SYNC_" + sync.upper() if sync in ("pending", "failed") else None, data)

    def _local(self, principal, req):
        payload = req["payload"]
        sql = "SELECT body,sync FROM checkpoints WHERE principal=? AND workspace=?"
        args = [principal, req["workspace_id"]]
        for field, column in (("checkpoint_id", "id"), ("task", "task")):
            if field in payload:
                sql += f" AND {column}=?"
                args.append(payload[field])
        with closing(self.ledger.connect()) as db:
            row = db.execute(sql + " ORDER BY rowid DESC LIMIT 1", args).fetchone()
        return (json.loads(row[0]), row[1]) if row else None

    def _load(self, principal, req, target):
        local = self._local(principal, req)
        payload = req["payload"]
        if "fence" not in payload:
            return self._state_response(req, *local) if local else self._response(req, "failed", code="CHECKPOINT_NOT_FOUND")
        try:
            if target is None:
                raise ValueError("Memory unavailable")
            row = target.call("checkpoint_load", task=payload["task"], fence=payload["fence"])
            if row is None:
                raise ValueError("No remote checkpoint")
            if (not isinstance(row, dict) or type(row.get("seq")) is not int or row["seq"] < 1
                    or type(row.get("fence")) is not int or not 1 <= row["fence"] <= payload["fence"]
                    or not isinstance(row.get("agent"), str) or not row["agent"]):
                raise ValueError("Invalid remote checkpoint metadata")
            raw = row["state"]
            if not isinstance(raw, str) or len(raw.encode()) > MAX_STATE_BYTES:
                raise ValueError("Invalid remote state")
            state = json.loads(raw)
            if (set(state) != {"workspace", "revision", "checkpoint_id", "milestone", "task", "next_action", "blockers", "evidence"}
                    or state["workspace"] != req["workspace_id"] or state["task"] != payload["task"]
                    or not isinstance(state["revision"], str) or not state["revision"]):
                raise ValueError("Invalid remote identity")
            validate_request("checkpoint", dict(req, payload={"checkpoint_id": state["checkpoint_id"]}))
            validate_request("checkpoint", dict(req, action="save", expected_revision=state["revision"],
                payload={k: state[k] for k in ("milestone", "task", "next_action", "blockers", "evidence")}))
            return self._state_response(req, state, "ok")
        except Exception:
            return self._state_response(req, local[0], "failed") if local else self._response(req, "failed", code="MEMORY_SYNC_FAILED")
