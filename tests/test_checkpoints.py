import asyncio
import json
import tempfile
import unittest
from contextlib import asynccontextmanager
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch

from mcp_ssh.checkpoints import CheckpointService, MemoryTarget
from mcp_ssh.command_policy import CommandPolicy
from mcp_ssh.registry import Registry, Workspace
from mcp_ssh.replay import ReplayLedger
from mcp_ssh.revision import snapshot
from mcp_ssh.router import Router
from mcp_ssh.contracts import ContractError


class CheckpointTests(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        root = Path(tmp.name)
        self.work, other, self.locks, ledger = [root / n for n in ("w", "other", "locks", "ledger")]
        for p in (self.work, other, self.locks, ledger):
            p.mkdir(mode=0o700)
        policy = CommandPolicy(frozenset({"inspection"}), frozenset({"ls"}))
        self.registry = Registry({"w": Workspace(self.work, frozenset({"p", "q"}), policy),
                                  "other": Workspace(other, frozenset({"p"}), policy)})
        self.ledger = ReplayLedger(ledger)
        self.calls, self.remote = [], None
        self.fence = 2
        self.unavailable = False
        self.slow = False

        @asynccontextmanager
        async def session():
            yield SimpleNamespace(call_tool=self.call_tool)

        self.target = MemoryTarget("project-w", session)
        self.service = self.create()
        self.router = Router(None, None, None, checkpoints=self.service)
        self.revision = snapshot(self.work)

    async def call_tool(self, name, arguments):
        self.calls.append((name, arguments))
        if self.slow:
            await asyncio.sleep(10)
        if self.unavailable or arguments["fence"] != self.fence:
            return SimpleNamespace(isError=True)
        if name == "checkpoint_save":
            # Verify local durable record exists before making the remote call.
            data = self.service.run("p", "checkpoint", self.req("load", {}))
            self.assertEqual(data["data"]["memory_sync"], "pending")
            self.remote = {"seq": 1, "fence": self.fence, "agent": "p", "state": arguments["state"]}
            result = 1
        else:
            result = self.remote
        return SimpleNamespace(isError=False, structuredContent={"result": result})

    def create(self):
        return CheckpointService(self.registry, self.ledger, self.locks, {("p", "w"): self.target})

    def req(self, action, payload, request_id="load", workspace="w"):
        req = dict(version="1.0", action=action, workspace_id=workspace, request_id=request_id, payload=payload)
        if action == "save":
            req["expected_revision"] = self.revision
        return req

    def save(self, request_id="save", **extra):
        return self.req("save", dict(milestone="M8", task="task-a", evidence=["test-1"],
                                    next_action="runtime", blockers=[], **extra), request_id)

    def call(self, req, principal="p"):
        return self.router.call(principal, "checkpoint", req)

    def test_local_restart_replay_isolation(self):
        req = self.save()
        saved = self.call(req)
        self.assertEqual(saved["status"], "ok")
        self.assertEqual(saved["data"]["memory_sync"], "disabled")
        self.assertEqual(self.call(req), saved)
        self.assertEqual(self.call(dict(req, payload=dict(req["payload"], next_action="changed")))["status"], "conflict")
        identifier = {"checkpoint_id": saved["data"]["checkpoint_id"]}
        restarted = self.create()
        self.assertEqual(restarted.run("p", "checkpoint", self.req("load", identifier))["data"], saved["data"])
        self.assertEqual(self.call(self.req("load", identifier), "q")["summary"], "CHECKPOINT_NOT_FOUND")
        self.assertEqual(self.call(self.req("load", identifier, workspace="other"))["summary"], "CHECKPOINT_NOT_FOUND")
        self.assertEqual(self.call(self.req("load", {}), "unknown")["status"], "denied")
        self.assertFalse(self.calls)

    def test_fenced_sync_and_remote_load(self):
        req = self.save(fence=2)
        result = self.call(req)
        self.assertEqual(result["status"], "ok")
        self.assertEqual(result["data"]["memory_sync"], "ok")
        self.assertEqual(self.call(req), result)
        self.assertEqual(len(self.calls), 1)
        self.assertEqual(set(self.calls[0][1]), {"task", "fence", "event", "state"})
        self.assertEqual(self.calls[0][1]["event"], result["data"]["checkpoint_id"])
        loaded = self.call(self.req("load", {"task": "task-a", "fence": 2}))
        self.assertEqual(loaded["data"], result["data"])
        # Remote payload cannot cross workspace scope.
        self.remote["state"] = json.dumps(dict(json.loads(self.remote["state"]), workspace="other"))
        rejected = self.call(self.req("load", {"task": "task-a", "fence": 2}))
        self.assertEqual(rejected["status"], "partial")
        self.assertEqual(rejected["data"]["memory_sync"], "failed")

    def test_failure_preserves_local_and_no_replay(self):
        req = self.save(fence=1)
        failed = self.call(req)
        self.assertEqual(failed["status"], "partial")
        self.assertEqual(failed["data"]["memory_sync"], "failed")
        self.assertEqual(self.call(req), failed)
        self.assertEqual(len(self.calls), 1)
        self.unavailable = True
        fallback = self.call(self.req("load", {"task": "task-a", "fence": 2}))
        self.assertEqual(fallback["data"], failed["data"])
        self.assertEqual(self.call(self.req("load", {"task": "other", "fence": 2}))["status"], "failed")
        self.assertEqual(self.call(self.req("load", {}))["data"], failed["data"])

    def test_stale_bounds_and_mapping(self):
        stale = dict(self.save(), expected_revision="stale")
        self.assertEqual(self.call(stale)["summary"], "STALE_REVISION")
        oversized = self.save("large")
        oversized["payload"]["next_action"] = "x" * 12000
        self.assertEqual(self.call(oversized)["summary"], "CHECKPOINT_TOO_LARGE")
        self.assertEqual(self.call(self.req("load", {}))["summary"], "CHECKPOINT_NOT_FOUND")
        with self.assertRaises(ContractError):
            self.call(self.req("load", {"fence": 2}))
        with self.assertRaises(ValueError):
            CheckpointService(self.registry, self.ledger, self.locks,
                              {("p", "w"): self.target, ("p", "other"): self.target})
        with self.assertRaises(PermissionError):
            CheckpointService(self.registry, self.ledger, self.locks, {("q", "other"): self.target})
        self.assertFalse(self.calls)

    def test_timeout_preserves_local(self):
        self.slow = True
        wait_for = asyncio.wait_for
        async def short_wait(task, timeout):
            return await wait_for(task, .01)
        with patch("mcp_ssh.checkpoints.asyncio.wait_for", new=short_wait):
            result = self.call(self.save(fence=2))
        self.assertEqual(result["status"], "partial")
        self.assertEqual(result["data"]["memory_sync"], "failed")
        self.assertEqual(self.call(self.req("load", {}))["data"], result["data"])

    def test_missing_target_reports_partial(self):
        result = self.call(self.save(fence=2), "q")
        self.assertEqual(result["status"], "partial")
        self.assertEqual(result["data"]["memory_sync"], "failed")
        self.assertFalse(self.calls)
