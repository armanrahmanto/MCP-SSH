import unittest
from unittest.mock import patch, Mock
from mcp_ssh import workspace_admin as admin
from mcp_ssh.router import Router


class WorkspaceAdminTests(unittest.TestCase):
    approved = {"demo": {"repo": "owner/repo", "branch": "main", "size": 1024}}

    def test_router_catalog_denial_and_accepted_status(self):
        router = Router(None, None, None, workspace_admin=admin.WorkspaceAdmin())
        def call(action, alias="demo"):
            return router.call("owner", "workspace", dict(version="1.0", workspace_id=alias,
                               request_id="r1", action=action, payload={}))
        running = dict(workspace_id="demo", request_id="r1", state="running")
        with patch.object(admin, "catalog", return_value=self.approved), \
             patch.object(admin, "provision", return_value=running) as provision, \
             patch.object(admin, "status", return_value=running):
            self.assertEqual(call("catalog")["data"]["workspaces"], self.approved)
            self.assertEqual(call("provision", "outside")["status"], "denied")
            provision.assert_not_called()
            self.assertEqual(call("provision")["status"], "accepted")
            self.assertEqual(call("provision_status")["data"], running)

    def test_broker_only_invokes_approved_fixed_operation_once(self):
        running = dict(workspace_id="demo", request_id="r1", state="running")
        request = dict(workspace_id="demo", request_id="r1")
        conn = Mock()
        import os, struct, stat
        conn.getsockopt.return_value = struct.pack("3i", 1, os.getuid(), os.getgid())
        with patch.object(admin.pwd, "getpwnam", return_value=Mock(pw_uid=os.getuid())), \
             patch.object(admin, "receive", return_value=request), \
             patch.object(admin, "catalog", return_value=self.approved), \
             patch.object(admin, "status", return_value={"state":"not_requested"}) as status, \
             patch.object(admin, "save", return_value=running) as save, \
             patch.object(admin.os, "stat", return_value=Mock(st_mode=stat.S_IFREG|0o700, st_uid=0)), \
             patch.object(admin.subprocess, "run") as run:
            admin.handle(conn)
            run.assert_called_once()
            self.assertEqual(run.call_args.args[0], [admin.MANAGER, "ensure", "demo", "owner/repo", "main", "--size", "1024"])
            self.assertEqual(save.call_args.args[-1], "ready")
            status.return_value = running
            admin.handle(conn)
            run.assert_called_once()
            request["workspace_id"] = "outside"
            admin.handle(conn)
            run.assert_called_once()
            request["command"] = "arbitrary"
            with self.assertRaises(ValueError):
                admin.handle(conn)
