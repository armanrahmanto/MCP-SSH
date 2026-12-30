import json
import unittest
from unittest.mock import patch
from mcp.shared.memory import create_connected_server_and_client_session
from mcp_ssh.host import HostDiagnostics
from mcp_ssh.contracts import ContractError
from mcp_ssh.router import Router,build_mcp

PKG="libpq-dev"
SERVICE="demo-test.service"
POLICY={"operations":[],"services":[],"packages":[PKG,"gcc"],"journal_services":[SERVICE]}
PLAN="""Reading package lists...
0 upgraded, 2 newly installed, 0 to remove and 3 not upgraded.
Inst libpq5 (18.1-1 Debian:stable [amd64])
Inst libpq-dev (18.1-1 Debian:stable [amd64])
Conf libpq5 (18.1-1 Debian:stable [amd64])
Conf libpq-dev (18.1-1 Debian:stable [amd64])
"""
CACHE=PKG+":\n  Installed: (none)\n  Candidate: 18.1-1\n"


def req(action,payload):
    return dict(version="1.0",target="host",request_id="r1",action=action,payload=payload)


class DependencyTests(unittest.TestCase):
    def setUp(self):
        self.host=HostDiagnostics("owner",POLICY)

    def test_preflight(self):
        with patch("mcp_ssh.host.capture") as runner:
            self.assertEqual(self.host.run("owner",req("package_plan",{"packages":[PKG,"other"]}))["status"],"denied")
            self.assertEqual(self.host.run("other",req("package_plan",{"packages":[PKG]}))["status"],"denied")
            self.assertEqual(self.host.run("owner",req("journal_summary",{"service":"other.service"}))["status"],"denied")
            for action,payload in [("package_plan",{"packages":["--help"]}),("package_install",{"packages":[PKG]}),("journal_summary",{"service":"*.service"})]:
                with self.assertRaises(ContractError):
                    self.host.run("owner",req(action,payload))
            runner.assert_not_called()
        legacy=HostDiagnostics("owner",{"operations":[],"services":[]})
        with self.assertRaises(ContractError):
            legacy.run("owner",req("package_status",{"packages":[PKG]}))

    def test_status_and_plan(self):
        with patch("mcp_ssh.host.capture",side_effect=[("OK","libpq-dev:amd64\t18.1-1\tii \n"),("COMMAND_FAILED",None)]):
            result=self.host.run("owner",req("package_status",{"packages":[PKG,"gcc"]}))
            self.assertEqual(result["status"],"partial")
            self.assertTrue(result["data"]["packages"][PKG]["installed"])
            self.assertNotIn("installed",result["data"]["packages"]["gcc"])
        with patch("mcp_ssh.host.capture",side_effect=[("OK",CACHE),("OK",PLAN)]) as runner:
            result=self.host.run("owner",req("package_plan",{"packages":[PKG]}))
            self.assertEqual(result["status"],"ok",result)
            self.assertEqual(result["data"]["new_installs"],2)
            self.assertTrue(result["data"]["simulation_only"])
            self.assertFalse(result["data"]["installation_authorized"])
            self.assertEqual(len(result["data"]["plan_sha256"]),64)
            self.assertEqual(runner.call_args.args[0],("/usr/bin/apt-get","--simulate","--no-install-recommends","--no-remove","install","--",PKG))
        for bad in [PLAN.replace("2 newly installed","1 newly installed"),PLAN.replace("Inst libpq5 (18.1-1 Debian:stable [amd64])","Inst libpq5 invalid"), "unrecognized"]:
            with patch("mcp_ssh.host.capture",side_effect=[("OK",CACHE),("OK",bad)]):
                self.assertEqual(self.host.run("owner",req("package_plan",{"packages":[PKG]}))["status"],"failed")
        with patch("mcp_ssh.host.capture",return_value=("OK","")) as runner:
            self.assertEqual(self.host.run("owner",req("package_plan",{"packages":[PKG]}))["summary"],"PACKAGE_CANDIDATE_UNAVAILABLE")
            runner.assert_called_once()

    def test_journal_metadata_no_secrets(self):
        raw=json.dumps({"__REALTIME_TIMESTAMP":"123456","PRIORITY":"3","MESSAGE":"password=secret-raw"})
        with patch("mcp_ssh.host.capture",return_value=("OK",raw)) as runner:
            result=self.host.run("owner",req("journal_summary",{"service":SERVICE}))
            self.assertEqual(result["data"]["priority_counts"]["3"],1)
            self.assertNotIn("secret-raw",json.dumps(result))
            self.assertIn("--unit="+SERVICE,runner.call_args.args[0])
        with patch("mcp_ssh.host.capture",return_value=("OK","")):
            result=self.host.run("owner",req("journal_summary",{"service":SERVICE}))
            self.assertEqual(result["data"]["visibility"],"accessible_entries_only")
            self.assertEqual(result["data"]["visible_entries"],0)


class Discovery(unittest.IsolatedAsyncioTestCase):
    async def test_opt_in_schema(self):
        router=Router(None,None,None,host=HostDiagnostics("owner",POLICY))
        async with create_connected_server_and_client_session(build_mcp(router,"owner")) as client:
            tools={x.name:x for x in (await client.list_tools()).tools}
            self.assertEqual(len(tools),9)
            schema=json.dumps(tools["host"].inputSchema)
            self.assertIn("package_plan",schema)
            self.assertIn("journal_summary",schema)
            self.assertNotIn("service_restart",schema)
            result=await client.call_tool("host",{"request":req("catalog",{})})
            self.assertFalse(result.isError,result)
            data=(result.structuredContent or json.loads(result.content[0].text))["data"]
            self.assertEqual(data["journal_services"],[SERVICE])
