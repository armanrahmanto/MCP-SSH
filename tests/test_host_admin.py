import json
import os
from pathlib import Path
import socket
import tempfile
import unittest
from unittest.mock import patch
from types import SimpleNamespace
from mcp_ssh import host_admin as admin
from mcp_ssh.host import HostDiagnostics
from mcp_ssh.router import Router, build_mcp
from mcp.shared.memory import create_connected_server_and_client_session

A="demo-dev.service"
B="other-stage.service"


class BrokerTests(unittest.TestCase):
    def test_receipts_replay_and_fence(self):
        with tempfile.TemporaryDirectory() as tmp:
            root=Path(tmp)
            (root/"receipts").mkdir()
            (root/"approved.json").write_text(json.dumps([A,B]))
            # Local namespace cannot create root-owned test files. Mock only
            # ownership/identity probes; socket framing and durable I/O are real.
            with patch.object(admin,"ROOT",root), patch.object(admin,"trusted_dir",side_effect=lambda p:p), \
                 patch.object(admin,"trusted_json",side_effect=lambda p:json.loads(p.read_text())), \
                 patch.object(admin.pwd,"getpwnam",return_value=SimpleNamespace(pw_uid=os.getuid())), \
                 patch.object(admin.os,"fstat",return_value=SimpleNamespace(st_mode=0o100600,st_uid=0)), \
                 patch.object(admin,"restart",return_value="ready") as restart:
                def request(oid,unit):
                    client,server=socket.socketpair()
                    with client,server:
                        admin.send(client,{"operation_id":oid,"service":unit})
                        admin.handle(server)
                        return admin.receive(client)
                self.assertEqual(request("r1",A)["state"],"running")
                self.assertEqual(admin.status("r1")["state"],"ready")
                self.assertEqual(request("r1",A)["state"],"ready")
                self.assertEqual(request("r1",B)["state"],"conflict")
                self.assertEqual(request("r2","unknown-test.service")["state"],"denied")
                restart.assert_called_once_with(A)
                client,server=socket.socketpair()
                with server:
                    admin.send(client,{"operation_id":"lost","service":B})
                    client.close()
                    admin.handle(server)
                self.assertEqual(admin.status("lost")["state"],"ready")
                self.assertEqual(request("lost",B)["state"],"ready")
                self.assertEqual(restart.call_count,2)
                admin.save("interrupted",B,"running")
                self.assertEqual(request("r3",A)["state"],"blocked")
                admin.save("interrupted",B,"uncertain")
                self.assertEqual(request("r4",A)["state"],"blocked")
                self.assertEqual(restart.call_count,2)
                self.assertEqual(admin.status("r1")["state"],"ready")
                with self.assertRaises(ValueError):
                    admin.status("../escape")

    def test_restart_evidence(self):
        with patch.object(admin,"invocation",side_effect=["a"*32,"b"*32]), \
                patch("mcp_ssh.host.capture",return_value=("OK","")) as capture:
            self.assertEqual(admin.restart(A),"ready")
            self.assertEqual(capture.call_args.args[0][-3:],("try-restart","--",A))
        with patch.object(admin,"invocation",return_value="a"*32), \
                patch("mcp_ssh.host.capture",return_value=("TIMEOUT",None)):
            self.assertEqual(admin.restart(A),"uncertain")
        with patch.object(admin,"invocation",return_value=None), \
                patch("mcp_ssh.host.capture") as capture:
            self.assertEqual(admin.restart(A),"failed")
            capture.assert_not_called()
        props=f"Id={A}\nLoadState=loaded\nActiveState=active\nUser=root\nInvocationID={'a'*32}\n"
        with patch("mcp_ssh.host.capture",return_value=("OK",props)):
            self.assertIsNone(admin.invocation(A))

    def test_no_production_units(self):
        with patch.object(admin,"trusted_dir",side_effect=lambda p:p), \
                patch.object(admin,"trusted_json",return_value=["mcp-tunnel.service"]):
            with self.assertRaises(ValueError):
                admin.catalog()


class HostAdminDiscovery(unittest.IsolatedAsyncioTestCase):
    async def test_opt_in_and_result(self):
        host=HostDiagnostics("owner",{"operations":[],"services":[],"restart_enabled":True})
        r=Router(None,None,None,host=host)
        req=dict(version="1.0",target="host",request_id="r1",action="service_restart",payload={"service":A})
        self.assertEqual(r.call("other","host",req)["status"],"denied")
        with patch.object(admin,"catalog",return_value=[A]), \
                patch.object(admin,"submit",return_value={"operation_id":"r1","service":A,"state":"running"}) as submit:
            async with create_connected_server_and_client_session(build_mcp(r,"owner")) as client:
                tools={x.name:x for x in (await client.list_tools()).tools}
                self.assertIn("service_restart",json.dumps(tools["host"].inputSchema))
                result=await client.call_tool("host",{"request":req})
                self.assertFalse(result.isError)
                self.assertEqual((result.structuredContent or json.loads(result.content[0].text))["status"],"accepted")
                submit.assert_called_once_with("r1",A)
        with patch.object(admin,"status",return_value={"operation_id":"r1","service":A,"state":"ready"}):
            result=r.call("owner","host",dict(req,action="restart_status",payload={"operation_id":"r1"}))
            self.assertEqual(result["status"],"ok")
