import json
import tempfile
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch
from mcp import types
from mcp.shared.memory import create_connected_server_and_client_session
from mcp_ssh.command_policy import CommandPolicy, GlobalCommandPolicy, PolicyDenied
from mcp_ssh.command_approval import CommandApproval
from mcp_ssh.registry import Registry, Workspace
from mcp_ssh.replay import ReplayLedger
from mcp_ssh.router import Router, build_mcp
from mcp_ssh.dispatcher import Dispatcher
from mcp_ssh.revision import snapshot
from mcp_ssh.batch import StepResult
from mcp_ssh.policy_migration import preview
from mcp_ssh.__main__ import load_server

GLOBAL = {"revision": "review-1", "groups": ["inspection", "python"],
          "executables": ["ls", "python3"]}
LEGACY = CommandPolicy(frozenset({"inspection", "git_read"}), frozenset({"ls", "git"}))
OTHER = CommandPolicy(frozenset({"python"}), frozenset({"python3"}))


class GlobalPolicyTests(unittest.IsolatedAsyncioTestCase):
    async def test_native_global_approval_and_legacy_rollback(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            for name in ("one", "two", "ledger", "locks"):
                (root/name).mkdir(mode=0o700)
            global_policy = GlobalCommandPolicy.from_config(GLOBAL)
            old = Registry({"one": Workspace(root/"one", frozenset({"owner"}), LEGACY),
                            "two": Workspace(root/"two", frozenset({"owner"}), OTHER)})
            registry = Registry({"one": Workspace(root/"one", frozenset({"owner"}), global_policy.for_workspace(LEGACY)),
                                 "two": Workspace(root/"two", frozenset({"owner"}), global_policy.for_workspace(OTHER))})
            ledger = ReplayLedger(root/"ledger")
            legacy = CommandApproval(old, ledger, "v1")
            ledger.approve_commands(legacy.scope("owner", "one", old.authorize("owner", "one")), ["pwd"])
            approval = CommandApproval(registry, ledger, "v1", global_policy)
            calls, prompts = [], []
            class Backend:
                def run(self, argv, *args):
                    calls.append(argv)
                    return StepResult("ok", 0, 1)
            dispatcher = Dispatcher(registry, ledger, root/"locks", lambda *args: Backend(), approval)
            router = Router(None, dispatcher, None, command_approval=approval)
            async def elicit(ctx, params):
                prompts.append(params.message)
                return types.ElicitResult(action="accept", content={"allow": len(prompts) == 1})
            async with create_connected_server_and_client_session(build_mcp(router, "owner"), elicitation_callback=elicit) as client:
                async def call(action, alias, payload, rid):
                    req = dict(version="1.0", workspace_id=alias, request_id=rid, action=action, payload=payload)
                    if action == "run":
                        req["expected_revision"] = snapshot(root/alias)
                    res = await client.call_tool("execute", {"request": req})
                    self.assertFalse(res.isError, res)
                    return res.structuredContent or json.loads(res.content[0].text)
                run = {"steps": [{"argv": ["ls"]}, {"argv": ["pwd"]}]}
                # Existing scoped approval is not expanded. Whole batch fails before executing ls.
                self.assertEqual((await call("run", "one", run, "r1"))["summary"], "COMMAND_APPROVAL_REQUIRED")
                self.assertEqual(calls, [])
                self.assertEqual((await call("authorize", "one", {"commands": ["pwd"]}, "r2"))["status"], "ok")
                self.assertIn("server-global", prompts[0])
                self.assertEqual((await call("run", "two", run, "r3"))["status"], "ok")
                self.assertEqual((await call("authorize", "two", {"commands": ["pwd"]}, "r4"))["status"], "ok")
                self.assertEqual(len(prompts), 1)
                self.assertEqual((await call("authorize", "two", {"commands": ["sudo"]}, "r5"))["status"], "denied")
                self.assertEqual((await call("authorize", "unknown", {"commands": ["pwd"]}, "r6"))["status"], "denied")
                self.assertEqual(len(calls), 2)
            w = registry.authorize("owner", "two")
            self.assertEqual(CommandApproval(registry, ReplayLedger(root/"ledger"), "v1", global_policy)
                             .policy("owner", "two", w).check(["pwd"]), ("pwd",))
            for policy in (CommandApproval(registry, ledger, "v2", global_policy),
                           CommandApproval(registry, ledger, "v1", GlobalCommandPolicy.from_config({**GLOBAL, "revision": "review-2"}))):
                with self.assertRaises(PolicyDenied):
                    policy.policy("owner", "two", w).check(["pwd"])
            with self.assertRaises(PermissionError):
                registry.authorize("other", "two")
            self.assertEqual(legacy.policy("owner", "one", old.authorize("owner", "one")).check(["pwd"]), ("pwd",))
            with self.assertRaises(PolicyDenied):
                legacy.policy("owner", "two", old.authorize("owner", "two")).check(["pwd"])

    def test_config_opt_in_git_preservation_and_preview(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            for name in ("one", "two", "state", "state/ledger"):
                (root/name).mkdir(mode=0o700)
            config = {"principal":"owner", "state_directory":str(root/"state"), "delegated_root":str(root/"delegate"),
                      "workspaces":{"one":{"root":str(root/"one"), "groups":sorted(LEGACY.groups), "executables":sorted(LEGACY.executables)},
                                    "two":{"root":str(root/"two"), "groups":sorted(OTHER.groups), "executables":sorted(OTHER.executables)}},
                      "command_approval_epoch":"v1"}
            registry = Registry({"one": Workspace(root/"one", frozenset({"owner"}), LEGACY),
                                 "two": Workspace(root/"two", frozenset({"owner"}), OTHER)})
            ledger = ReplayLedger(root/"state/ledger")
            approval = CommandApproval(registry, ledger, "v1")
            ledger.approve_commands(approval.scope("owner","one",registry.authorize("owner","one")), ["pwd"])
            before = ledger.path.read_bytes()
            report = preview(config)
            self.assertFalse(report["activation"])
            self.assertEqual(report["legacy_grants_status"], "read")
            self.assertEqual(report["workspaces"]["one"]["legacy_grants_not_migrated"], ["pwd"])
            self.assertEqual(report["workspaces"]["two"]["added_static"], ["ls"])
            self.assertEqual(ledger.path.read_bytes(), before)
            with patch("mcp_ssh.__main__.read_host_config", return_value=(config, SimpleNamespace(st_uid=0))), patch("mcp_ssh.__main__.create_server") as create:
                load_server(root/"config.json")
                self.assertEqual(create.call_args.args[1]["two"].policy, OTHER)
                self.assertIsNone(create.call_args.kwargs["global_command_policy"])
                config["global_command_policy"] = GLOBAL
                load_server(root/"config.json")
                ws = create.call_args.args[1]
                self.assertEqual(ws["one"].policy.check(["git", "status"]), ("git", "status"))
                for argv in (["git", "status"], ["sudo"], ["systemctl", "restart", "x"]):
                    with self.assertRaises(PolicyDenied):
                        ws["two"].policy.check(argv)
                self.assertEqual(ws["one"].policy.check(["python3"]), ("python3",))
                self.assertEqual(ws["two"].policy.check(["ls"]), ("ls",))
                with self.assertRaises(PolicyDenied):
                    ws["one"].policy.check(["git", "push"])
            with patch("mcp_ssh.__main__.read_host_config", return_value=(config, SimpleNamespace(st_uid=1000))):
                with self.assertRaises(PermissionError):
                    load_server(root/"config.json")
            for bad in ({**GLOBAL, "executables": ["sudo"]}, {**GLOBAL, "groups": ["git_read"]}, {**GLOBAL, "executables": "ls"}):
                with self.assertRaises(ValueError):
                    GlobalCommandPolicy.from_config(bad)
