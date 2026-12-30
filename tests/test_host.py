import json
import os
import unittest
from unittest.mock import patch
from mcp.shared.memory import create_connected_server_and_client_session
from mcp_ssh.contracts import ContractError
from mcp_ssh.host import HostDiagnostics, capture, trusted_executable
from mcp_ssh.router import Router, build_mcp


def req(action, payload):
    return dict(version="1.0",target="host",request_id="test1",action=action,payload=payload)


def policy():
    return HostDiagnostics("owner", {"operations":["memory","uptime"],"services":["demo.service"]})


class HostTests(unittest.TestCase):
    def test_policy_and_preflight(self):
        host = policy()
        self.assertEqual(host.run("other",req("catalog",{}))["status"],"denied")
        self.assertEqual(host.run("owner",req("catalog",{}))["data"]["services"],["demo.service"])
        with patch("mcp_ssh.host.capture") as runner:
            self.assertEqual(host.run("owner",req("diagnose",{"operations":["memory","disk"]}))["status"],"denied")
            self.assertEqual(host.run("owner",req("service_status",{"service":"other.service"}))["status"],"denied")
            for invalid in (req("service_status",{"service":"--help"}),
                            req("restart",{"service":"demo.service"}),
                            dict(req("catalog",{}),workspace_id="wanusada"),
                            req("diagnose",{"operations":["memory"],"argv":["sh"]})):
                with self.assertRaises(ContractError):
                    host.run("owner",invalid)
            runner.assert_not_called()
        for config in ({"operations":["sudo"],"services":[]},
                       {"operations":[],"services":["*.service"]},
                       {"operations":[],"services":[],"root":True}):
            with self.assertRaises(ValueError):
                HostDiagnostics("owner",config)

    def test_service_fixed_args_and_partial_failures(self):
        host = policy()
        with patch("mcp_ssh.host.capture",return_value=("OK","ActiveState=active\n")) as runner:
            result=host.run("owner",req("service_status",{"service":"demo.service"}))
            self.assertEqual(result["status"],"ok")
            args=runner.call_args.args[0]
            self.assertEqual(args[0],"/usr/bin/systemctl")
            self.assertEqual(args[-2:],("--","demo.service"))
            self.assertIn("show",args)
        with patch("mcp_ssh.host.capture",side_effect=[("OK","token=secretvalue"),("TIMEOUT",None)]):
            result=host.run("owner",req("diagnose",{"operations":["memory","uptime"]}))
            self.assertEqual(result["status"],"partial")
            self.assertNotIn("secretvalue",json.dumps(result))
            self.assertEqual(result["data"]["readings"]["uptime"],{"status":"TIMEOUT"})
        with patch("mcp_ssh.host.capture",return_value=("OK","x"*4000)):
            result=host.run("owner",req("diagnose",{"operations":["memory"]}))
            self.assertEqual(result["status"],"failed")
            self.assertEqual(result["data"]["readings"]["memory"],{"status":"OUTPUT_LIMIT"})

    @unittest.skipUnless(os.path.isfile("/usr/bin/free"), "Linux diagnostics required")
    def test_actual_read_only_and_bounded_capture(self):
        # The local user-namespace maps system binaries to nobody; CI runs
        # the strict ownership probe separately. Exercise real subprocesses.
        with patch("mcp_ssh.host.trusted_executable",side_effect=lambda path:path):
            self._actual_capture()

    def _actual_capture(self):
        result = policy().run("owner",req("diagnose",{"operations":["memory","uptime"]}))
        self.assertEqual(result["status"],"ok",result)
        self.assertIn("Mem:",result["data"]["readings"]["memory"]["output"])
        self.assertEqual(capture(("/usr/bin/sleep","2"),timeout=0.05),("TIMEOUT",None))
        self.assertEqual(capture(("/usr/bin/yes",),limit=128),("OUTPUT_LIMIT",None))
        self.assertEqual(capture(("/usr/bin/false",)),("COMMAND_FAILED",None))
        self.assertEqual(capture(("/usr/bin/nonexistent-mcp-test",)),("COMMAND_UNAVAILABLE",None))

    def test_trusted_executable(self):
        import tempfile
        with tempfile.NamedTemporaryFile() as stream:
            os.chmod(stream.name,0o777)
            with self.assertRaises(PermissionError):
                trusted_executable(stream.name)
        # Verify fail-closed behavior on non-root-mapped container binaries.
        if os.stat("/usr/bin/free").st_uid != 0:
            self.assertEqual(capture(("/usr/bin/free",)),("COMMAND_UNAVAILABLE",None))
        else:
            self.assertEqual(capture(("/usr/bin/free",))[0],"OK")

    def test_non_owner_config_rejected(self):
        from types import SimpleNamespace
        from mcp_ssh.__main__ import load_server
        with patch("mcp_ssh.__main__.read_host_config",return_value=(
                {"principal":"owner","host_diagnostics":{"operations":[],"services":[]}},
                SimpleNamespace(st_uid=1000))):
            with self.assertRaises(PermissionError):
                load_server("/unused-config.json")

    def test_busy(self):
        host=policy()
        with host.lock:
            self.assertEqual(host.run("owner",req("diagnose",{"operations":["memory"]}))["summary"],"HOST_BUSY")


class HostDiscovery(unittest.IsolatedAsyncioTestCase):
    async def test_optional_tool(self):
        router=Router(None,None,None,host=policy())
        async with create_connected_server_and_client_session(build_mcp(router,"owner")) as client:
            names={x.name for x in (await client.list_tools()).tools}
            self.assertEqual(names,{"workspace","inspect","execute","patch","validate","git","job","checkpoint","host"})
            result=await client.call_tool("host",{"request":req("catalog",{})})
            self.assertFalse(result.isError,result)
            self.assertEqual((result.structuredContent or json.loads(result.content[0].text))["status"],"ok")
            invalid=await client.call_tool("host",{"request":req("restart",{"service":"demo.service"})})
            self.assertTrue(invalid.isError)
