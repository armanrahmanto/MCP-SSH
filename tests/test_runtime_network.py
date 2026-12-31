import os
import errno
from pathlib import Path
import socket
import tempfile
import threading
import unittest
from unittest.mock import patch
from mcp_ssh.command_policy import CommandPolicy, GlobalCommandPolicy, PolicyDenied, USER_APPROVABLE
from mcp_ssh.registry import Workspace, Registry
from mcp_ssh.runtime_network import (RuntimeNetwork, HostServer, BridgeServer, relay, read_connect)
from mcp_ssh.sandbox import BubblewrapBackend


class RuntimeNetworkTests(unittest.TestCase):
    def require_sockets(self):
        try:
            for family in (socket.AF_UNIX, socket.AF_INET):
                with socket.socket(family, socket.SOCK_STREAM):
                    pass
        except OSError as exc:
            if exc.errno not in (errno.EPERM, errno.EACCES) or os.getenv("GITHUB_ACTIONS") == "true":
                raise
            self.skipTest("local executor prohibits socket creation")

    def test_connect_header_and_relay(self):
        for req, permitted in [(b"CONNECT example.com:443 HTTP/1.1", True),
                               (b"CONNECT localhost:443 HTTP/1.1", False),
                               (b"CONNECT example.com:80 HTTP/1.1", False)]:
            a,b=socket.socketpair()
            with a,b:
                a.sendall(req+b"\r\n\r\n")
                if permitted:
                    self.assertEqual(read_connect(b, {"example.com"}), "example.com")
                else:
                    with self.assertRaises(ValueError):
                        read_connect(b, {"example.com"})
        a,b=socket.socketpair()
        c,d=socket.socketpair()
        with a,b,c,d:
            t=threading.Thread(target=relay,args=(b,c),daemon=True)
            t.start()
            a.sendall(b"hello")
            self.assertEqual(d.recv(5), b"hello")
            d.sendall(b"world")
            self.assertEqual(a.recv(5), b"world")
            a.shutdown(socket.SHUT_WR); d.shutdown(socket.SHUT_WR)
            t.join(2)
            self.assertFalse(t.is_alive())

    def test_shell_explicit_only(self):
        default = CommandPolicy(frozenset({"python"}), frozenset({"python3"}))
        with self.assertRaises(PolicyDenied):
            default.check(["bash", "test.sh"])
        self.assertNotIn("bash", USER_APPROVABLE)
        global_policy = GlobalCommandPolicy.from_config({
            "revision":"shell1", "groups":["python","shell"], "executables":["python3","bash","sh"]})
        policy = global_policy.for_workspace(default)
        self.assertEqual(policy.check(["bash", "test.sh"]), ("bash","test.sh"))
        self.assertEqual(policy.check(["sh", "test.sh"]), ("sh","test.sh"))
        with self.assertRaises(PolicyDenied):
            policy.check(["sudo","id"])

    def test_policy_and_context(self):
        with tempfile.TemporaryDirectory() as root:
            policy = CommandPolicy(frozenset(), frozenset())
            base = Workspace(Path(root), frozenset({"p"}), policy)
            net = RuntimeNetwork.from_config({"revision":"a","hosts":["fapi.binance.com"]})
            enabled = Workspace(Path(root), base.principals, policy, runtime_network=net)
            self.assertNotEqual(base.context_identity(), enabled.context_identity())
            self.assertEqual(Registry({"x":enabled}).authorize("p","x").runtime_network, net)
            for host in ["127.0.0.1", "localhost", "*.example.com", "https://example.com", "a.com:443"]:
                with self.assertRaises(ValueError):
                    RuntimeNetwork.from_config({"revision":"a","hosts":[host]})

    def test_sandbox_arguments_keep_network_namespace(self):
        with tempfile.TemporaryDirectory() as root:
            net = RuntimeNetwork.from_config({"revision":"a","hosts":["fapi.binance.com"]})
            b = BubblewrapBackend(root, executable="/bin/true", runtime_network=net)
            legacy = b.command(("python3","-V"),".")
            self.assertIn("--unshare-all", legacy)
            self.assertNotIn("--share-net", legacy)
            self.assertNotIn("bridge", legacy)
            enabled = b.command(("python3","-V"),".", "/tmp/mock.sock")
            self.assertIn("--unshare-all", enabled)
            self.assertNotIn("--share-net", enabled)
            self.assertEqual(enabled[-3:], ["bridge","python3","-V"])
            self.assertFalse(net.applies(("git","status")))

    def test_host_denial_and_lifecycle(self):
        self.require_sockets()
        net = RuntimeNetwork.from_config({"revision":"a","hosts":["fapi.binance.com"]})
        with tempfile.TemporaryDirectory() as root:
            with net.proxy(root) as path:
                for request in [b"CONNECT localhost:443 HTTP/1.1", b"CONNECT fapi.binance.com:80 HTTP/1.1",
                                b"GET https://fapi.binance.com HTTP/1.1"]:
                    with socket.socket(socket.AF_UNIX, socket.SOCK_STREAM) as s:
                        s.settimeout(3)
                        s.connect(path)
                        s.sendall(request+b"\r\n\r\n")
                        self.assertIn(b"403", s.recv(4096))
            self.assertFalse(Path(path).exists())

    def test_bridge_connect_stream_and_denied_target(self):
        self.require_sockets()
        with tempfile.TemporaryDirectory() as root:
            incoming, outgoing = socket.socketpair()
            try:
                def echo():
                    with outgoing:
                        outgoing.sendall(outgoing.recv(8))
                thread = threading.Thread(target=echo)
                thread.start()
                with patch("mcp_ssh.runtime_network.public_connect", return_value=incoming) as connect:
                    with HostServer(root+"/proxy", ["example.com"]) as host, BridgeServer(root+"/proxy") as bridge:
                        for server in (host, bridge):
                            threading.Thread(target=server.serve_forever, daemon=True).start()
                        try:
                            with socket.create_connection(bridge.server_address,timeout=3) as client:
                                client.sendall(b"CONNECT example.com:443 HTTP/1.1\r\n\r\n")
                                self.assertIn(b"200", client.recv(4096))
                                client.sendall(b"stream")
                                self.assertEqual(client.recv(8), b"stream")
                            connect.assert_called_once_with("example.com")
                            with socket.create_connection(bridge.server_address,timeout=3) as client:
                                client.sendall(b"CONNECT other.example.com:443 HTTP/1.1\r\n\r\n")
                                self.assertIn(b"403", client.recv(4096))
                            connect.assert_called_once()
                        finally:
                            host.shutdown()
                            bridge.shutdown()
                thread.join(3)
                self.assertFalse(thread.is_alive())
            finally:
                incoming.close(); outgoing.close()

    def test_private_address_denied(self):
        from mcp_ssh.runtime_network import public_connect
        with patch("socket.getaddrinfo", return_value=[(socket.AF_INET,socket.SOCK_STREAM,6,"",("127.0.0.1",443))]):
            with self.assertRaises(PermissionError):
                public_connect("example.com")


@unittest.skipUnless(os.getenv("MCP_REQUIRE_RUNTIME_NETWORK") == "1", "network runtime gate not requested")
class RuntimeNetworkVpsTests(unittest.TestCase):
    def test_public_rest_and_wss_in_sandbox(self):
        from mcp_ssh.disk_guard import check_volume
        root = Path(os.environ["MCP_TEST_VOLUME"]).resolve(strict=True)
        check_volume(root)
        self.assertFalse(any(root.iterdir()), "dedicated empty test volume required")
        with tempfile.TemporaryDirectory() as state:
            def backend(net=None):
                return BubblewrapBackend(root, delegated_root=os.environ["MCP_TEST_CGROUP"],
                                         lock_directory=state, runtime_network=net)
            script = root / "probe.sh"
            script.write_text("printf 'shell-ok\\n'\n")
            try:
                result = backend().run(("bash", "probe.sh"), ".", 5)
                self.assertEqual(result.status, "ok", result.stderr)
                self.assertIn("shell-ok", result.stdout)
                net = RuntimeNetwork.from_config({"revision":"test1","hosts":["fapi.binance.com","fstream.binance.com"]})
                get = ("import json, urllib.request; "
                       "r=urllib.request.urlopen('https://fapi.binance.com/fapi/v1/time', timeout=8); "
                       "assert r.status==200 and isinstance(json.load(r)['serverTime'],int)")
                self.assertNotEqual(backend().run(("python3","-c",get),".",12).status, "ok")
                result = backend(net).run(("python3","-c",get),".",15)
                self.assertEqual(result.status,"ok",result.stderr)
                denied = "import urllib.request; urllib.request.urlopen('https://example.com/', timeout=5)"
                self.assertEqual(backend(net).run(("python3","-c",denied),".",8).status, "failed")
                direct = ("import socket; s=socket.socket(); s.settimeout(1); "
                          "assert s.connect_ex(('192.0.2.1',443)) != 0")
                self.assertEqual(backend(net).run(("python3","-c",direct),".",5).status,"ok")
                ws = r"""
import os, ssl, socket, http.client, base64, hashlib, json
from urllib.parse import urlsplit
p=urlsplit(os.environ['HTTPS_PROXY'])
c=http.client.HTTPSConnection(p.hostname,p.port,timeout=10,context=ssl.create_default_context())
c.set_tunnel('fstream.binance.com',443)
c.connect()
s=c.sock
key=base64.b64encode(os.urandom(16)).decode()
s.sendall(('GET /market/ws/btcusdt@aggTrade HTTP/1.1\r\nHost: fstream.binance.com\r\nUpgrade: websocket\r\nConnection: Upgrade\r\nSec-WebSocket-Key: '+key+'\r\nSec-WebSocket-Version: 13\r\n\r\n').encode())
header=b''
while not header.endswith(b'\r\n\r\n') and len(header)<8192:
    chunk=s.recv(1)
    assert chunk
    header+=chunk
assert header.startswith(b'HTTP/1.1 101')
accept=base64.b64encode(hashlib.sha1((key+'258EAFA5-E914-47DA-95CA-C5AB0DC85B11').encode()).digest())
assert accept in header
# Verify an actual bounded, complete server data frame, not just its opcode.
def read_exact(size):
    data=b''
    while len(data)<size:
        part=s.recv(size-len(data))
        assert part, "WebSocket closed before market event"
        data+=part
    return data
first, second=read_exact(2)
assert first==0x81 and not second&0x80, "Expected unmasked final text frame"
size=second&0x7f
assert size!=127, "Unexpected 64-bit market event size"
if size==126:
    size=int.from_bytes(read_exact(2),'big')
assert 0<size<=8192, "Unexpected market event size"
event=json.loads(read_exact(size))
assert event.get('e')=='aggTrade' and event.get('s')=='BTCUSDT', event
c.close()
"""
                result=backend(net).run(("python3","-c",ws),".",25)
                self.assertEqual(result.status,"ok",result.stderr)
            finally:
                script.unlink(missing_ok=True)


if __name__ == "__main__":
    unittest.main()
