import json
import socket
import subprocess
import unittest
from unittest.mock import MagicMock, patch

from mcp_ssh.network import NetworkAccess, endpoint, probe, resolve_public, run_probe


def req(action, payload, workspace="trade"):
    return dict(version="1.0", request_id="test", workspace_id=workspace, action=action, payload=payload)


class Registry:
    def authorize(self, principal, workspace):
        if principal != "owner" or workspace not in ("trade", "other"):
            raise PermissionError()


class NetworkTests(unittest.TestCase):
    def setUp(self):
        self.access = NetworkAccess(Registry(), {"trade": None, "other": None},
                                    {"trade": {"time": "https://example.com/time", "ws": "wss://example.com/ws"}})

    def test_policy_and_catalog(self):
        self.assertEqual(self.access.run("owner", req("catalog", {}))["data"],
                         {"endpoints": {"time": "https", "ws": "wss"}})
        with patch("mcp_ssh.network.run_probe") as runner:
            for principal, r in [("other", req("probe", {"endpoint": "time"})),
                                 ("owner", req("probe", {"endpoint": "time"}, "other")),
                                 ("owner", req("probe", {"endpoint": "unapproved"}))]:
                self.assertEqual(self.access.run(principal, r)["status"], "denied")
            runner.assert_not_called()

    def test_invalid_url_config(self):
        for url in ("http://example.com/a", "https://127.0.0.1/a", "https://user@example.com/a",
                    "https://localhost/a", "https://example.com:8080/a", "https://example.com/a#x",
                    "https://example.com/a\r\nx", "https://example.com/a\\x"):
            with self.subTest(url=url), self.assertRaises(ValueError):
                endpoint(url)

    def test_reject_mixed_private_dns(self):
        def addr(ip):
            return (socket.AF_INET, socket.SOCK_STREAM, 6, "", (ip, 443))
        with patch("socket.getaddrinfo", return_value=[addr("8.8.8.8"), addr("10.0.0.1")]):
            self.assertRaises(PermissionError, resolve_public, "example.com")
        with patch("socket.getaddrinfo", return_value=[addr("8.8.8.8")]):
            self.assertEqual(resolve_public("example.com"), [addr("8.8.8.8")])

    def test_response_and_redirect(self):
        with patch("mcp_ssh.network.resolve_public"), patch("mcp_ssh.network.PinnedHTTPS") as factory:
            con = factory.return_value
            response = con.getresponse.return_value.__enter__.return_value
            response.status = 302
            self.assertEqual(probe("https://example.com/time"), ("HTTP_ERROR", {"http_status": 302}))
            self.assertEqual(con.request.call_count, 1)
            response.read.assert_not_called()
            response.status = 200
            response.getheader.return_value = "application/json"
            response.read.return_value = b"x"*4097
            status, data = probe("https://example.com/time")
            self.assertEqual(status, "OK")
            self.assertEqual(len(data["body"]), 4096)
            self.assertTrue(data["body_truncated"])

    def test_ws_accept_and_reject(self):
        with patch("mcp_ssh.network.resolve_public"), patch("mcp_ssh.network.PinnedHTTPS") as factory:
            con = factory.return_value
            response = con.getresponse.return_value.__enter__.return_value
            response.status = 101
            def header(name, default=None):
                import base64, hashlib
                key = con.request.call_args.kwargs["headers"]["Sec-WebSocket-Key"]
                accept = base64.b64encode(hashlib.sha1((key + "258EAFA5-E914-47DA-95CA-C5AB0DC85B11").encode()).digest()).decode()
                return {"Upgrade":"websocket", "Connection":"Upgrade", "Sec-WebSocket-Accept":accept}.get(name, default)
            response.getheader.side_effect = header
            self.assertEqual(probe("wss://example.com/ws"), ("OK", {"http_status":101}))
            response.getheader.side_effect = None
            response.getheader.return_value = "invalid"
            self.assertEqual(probe("wss://example.com/ws")[0], "WEBSOCKET_HANDSHAKE_FAILED")
            response.read.assert_not_called()

    def test_worker_deadline_and_dispatch(self):
        with patch("subprocess.run", side_effect=subprocess.TimeoutExpired("worker", 12)):
            self.assertEqual(run_probe("https://example.com/time"), ("NETWORK_TIMEOUT", {}))
        with patch("mcp_ssh.network.run_probe", return_value=("DNS_FAILURE", {})) as runner:
            result = self.access.run("owner", req("probe", {"endpoint":"time"}))
            self.assertEqual((result["status"], result["summary"]), ("failed", "DNS_FAILURE"))
            runner.assert_called_once_with("https://example.com/time")

    def test_payload_rejects_arbitrary_url(self):
        from jsonschema.exceptions import ValidationError
        with self.assertRaises(ValidationError):
            self.access.run("owner", req("probe", {"endpoint":"time", "url":"https://example.com/"}))


class NetworkDiscovery(unittest.IsolatedAsyncioTestCase):
    async def test_optional_discovery(self):
        from mcp.shared.memory import create_connected_server_and_client_session
        from mcp_ssh.router import Router, build_mcp
        for configured in (False, True):
            access = NetworkAccess(Registry(), {"trade": None}, {"trade": {"time":"https://example.com/time"}}) if configured else None
            router = Router(None, None, None, network=access)
            async with create_connected_server_and_client_session(build_mcp(router, "owner")) as client:
                names = {x.name for x in (await client.list_tools()).tools}
                self.assertEqual("network" in names, configured)
                if configured:
                    result = await client.call_tool("network", {"request": req("catalog", {})})
                    self.assertFalse(result.isError, result)
                    self.assertEqual((result.structuredContent or json.loads(result.content[0].text))["status"],"ok")
                    result = await client.call_tool("network", {"request":req("probe", {"endpoint":"unapproved"})})
                    self.assertFalse(result.isError)
                    self.assertEqual((result.structuredContent or json.loads(result.content[0].text))["status"],"denied")


if __name__ == "__main__":
    unittest.main()
