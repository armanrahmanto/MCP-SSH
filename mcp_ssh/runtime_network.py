"""Opt-in HTTPS CONNECT for sandboxed development; never share host networking."""
from contextlib import contextmanager
from dataclasses import dataclass
import os
from pathlib import Path
import re
import select
import socket
import socketserver
import subprocess
import sys
import tempfile
import threading
import time

DOMAIN = re.compile(r"(?:[a-z0-9](?:[a-z0-9-]{0,61}[a-z0-9])?\.)+[a-z][a-z0-9-]{0,62}\Z")
COMMANDS = frozenset(("python", "python3", "pytest", "bash", "sh"))
SOCKET = "/run/mcp-runtime/proxy.sock"
WRAPPER = "/run/mcp-runtime/bridge.py"
CA = "/etc/ssl/certs"
MAX_HEADER = 8192
MAX_CONNECTIONS = 8


class RuntimeNetworkUnavailable(RuntimeError):
    pass


@dataclass(frozen=True)
class RuntimeNetwork:
    revision: str
    hosts: tuple[str, ...]

    @classmethod
    def from_config(cls, value):
        if (not isinstance(value, dict) or set(value) != {"revision", "hosts"}
                or not isinstance(value["revision"], str) or not 1 <= len(value["revision"]) <= 128
                or not isinstance(value["hosts"], list) or not 1 <= len(value["hosts"]) <= 32
                or any(not isinstance(h, str) or not DOMAIN.fullmatch(h) for h in value["hosts"])):
            raise ValueError("invalid runtime network policy; exact lowercase public DNS names required")
        return cls(value["revision"], tuple(sorted(set(value["hosts"]))))

    def applies(self, argv):
        return bool(argv and argv[0] in COMMANDS)

    @contextmanager
    def proxy(self, private_directory, launcher=lambda argv: argv):
        # A fresh Unix socket for one step. No host-facing TCP listener.
        with tempfile.TemporaryDirectory(prefix="net-", dir=private_directory) as directory:
            path = str(Path(directory) / "p.sock")
            if len(os.fsencode(path)) >= 100:
                raise RuntimeNetworkUnavailable("runtime proxy socket path too long")
            with subprocess.Popen(launcher([sys.executable, "-I", str(Path(__file__).resolve()),
                                   "host", path, *self.hosts]), stdin=subprocess.PIPE,
                                  stdout=subprocess.PIPE, stderr=subprocess.DEVNULL,
                                  env={"PATH": "/usr/bin:/bin"}, cwd="/") as worker:
                try:
                    if not select.select([worker.stdout], [], [], 5)[0] or worker.stdout.readline() != b"ready\n":
                        raise RuntimeNetworkUnavailable("runtime proxy startup failed")
                    yield path
                finally:
                    worker.stdin.close()
                    try:
                        worker.wait(timeout=1)
                    except subprocess.TimeoutExpired:
                        worker.kill()
                        worker.wait()

    def arguments(self, socket_path):
        if not Path(CA).is_dir():
            raise RuntimeNetworkUnavailable("runtime TLS certificates unavailable")
        return ["--dir", "/run/mcp-runtime", "--ro-bind", socket_path, SOCKET,
                "--ro-bind", str(Path(__file__).resolve()), WRAPPER,
                "--ro-bind", CA, CA]


def relay(a, b):
    # No payload logging; bounded buffer and idle timeout. Permit WS streams
    # for the lifetime of a bounded execution step.
    peers = {a: b, b: a}
    active = [a, b]
    for sock in active:
        sock.settimeout(10)
    deadline = time.monotonic() + 300
    while active and time.monotonic() < deadline:
        readable, _, _ = select.select(active, [], [], min(10, max(0, deadline-time.monotonic())))
        for src in readable:
            data = src.recv(65536)
            dst = peers[src]
            if data:
                dst.sendall(data)
            else:
                active.remove(src)
                try:
                    dst.shutdown(socket.SHUT_WR)
                except OSError:
                    pass


class BoundedThreads(socketserver.ThreadingMixIn):
    daemon_threads = True
    def process_request(self, request, address):
        if not self.slots.acquire(blocking=False):
            self.shutdown_request(request)
            return
        try:
            super().process_request(request, address)
        except BaseException:
            self.slots.release()
            raise

    def process_request_thread(self, request, address):
        try:
            super().process_request_thread(request, address)
        finally:
            self.slots.release()


class HostServer(BoundedThreads, socketserver.UnixStreamServer):
    def __init__(self, address, hosts):
        self.hosts = frozenset(hosts)
        self.slots = threading.BoundedSemaphore(MAX_CONNECTIONS)
        super().__init__(address, ConnectHandler)

    def handle_error(self, request, client_address):
        pass


def read_connect(sock, hosts):
    sock.settimeout(5)
    deadline = time.monotonic()+5
    header = bytearray()
    while not header.endswith(b"\r\n\r\n"):
        if len(header) >= MAX_HEADER or time.monotonic() >= deadline:
            raise ValueError("proxy header too large or slow")
        data = sock.recv(1)
        if not data:
            raise ValueError("incomplete proxy header")
        header.extend(data)
    method, authority, version = header.split(b"\r\n", 1)[0].decode("ascii").split(" ")
    host, sep, port = authority.partition(":")
    if method != "CONNECT" or version not in ("HTTP/1.0", "HTTP/1.1") or not sep or port != "443" or host.lower() not in hosts:
        raise ValueError("proxy target denied")
    return host.lower()


def public_connect(host):
    # Import only on host side. The bridge has no access to the host package.
    if __package__:
        from .network import resolve_public
    else:
        from network import resolve_public
    addresses = resolve_public(host)
    for family, kind, proto, _, address in addresses:
        upstream = socket.socket(family, kind, proto)
        try:
            upstream.settimeout(5)
            upstream.connect(address)
            return upstream
        except OSError:
            upstream.close()
    raise OSError("upstream unavailable")


class ConnectHandler(socketserver.BaseRequestHandler):
    def handle(self):
        try:
            host = read_connect(self.request, self.server.hosts)
        except (ValueError, UnicodeError, OSError):
            try:
                self.request.sendall(b"HTTP/1.1 403 Forbidden\r\nConnection: close\r\n\r\n")
            except OSError:
                pass
            return
        try:
            upstream = public_connect(host)
        except (OSError, ValueError):
            try:
                self.request.sendall(b"HTTP/1.1 502 Bad Gateway\r\nConnection: close\r\n\r\n")
            except OSError:
                pass
            return
        with upstream:
            try:
                self.request.sendall(b"HTTP/1.1 200 Connection Established\r\n\r\n")
                relay(self.request, upstream)
            except OSError:
                pass


class BridgeServer(BoundedThreads, socketserver.TCPServer):
    def __init__(self, path):
        self.path = path
        self.slots = threading.BoundedSemaphore(MAX_CONNECTIONS)
        super().__init__(("127.0.0.1", 0), BridgeHandler)

    def handle_error(self, request, client_address):
        pass


class BridgeHandler(socketserver.BaseRequestHandler):
    def handle(self):
        with socket.socket(socket.AF_UNIX, socket.SOCK_STREAM) as peer:
            try:
                peer.settimeout(5)
                peer.connect(self.server.path)
                relay(self.request, peer)
            except OSError:
                pass


def bridge(path, argv):
    with BridgeServer(path) as server:
        thread = threading.Thread(target=server.serve_forever, daemon=True)
        thread.start()
        proxy = "http://127.0.0.1:" + str(server.server_address[1])
        env = dict(os.environ, HTTPS_PROXY=proxy, https_proxy=proxy,
                   HTTP_PROXY=proxy, http_proxy=proxy, ALL_PROXY=proxy, all_proxy=proxy,
                   NO_PROXY="", no_proxy="")
        try:
            return subprocess.call(argv, env=env)
        finally:
            server.shutdown()


def main():
    if sys.argv[1] == "host":
        # -I removes the script directory from sys.path. Add only the installed
        # trusted package directory, never the workspace or caller environment.
        sys.path.insert(0, str(Path(__file__).resolve().parent))
        os.umask(0o077)
        with HostServer(sys.argv[2], sys.argv[3:]) as server:
            threading.Thread(target=server.serve_forever, daemon=True).start()
            print("ready", flush=True)
            sys.stdin.buffer.read()  # EOF on parent exit, including abrupt death
        return 0
    if sys.argv[1] == "bridge":
        return bridge(SOCKET, sys.argv[2:])
    return 2


if __name__ == "__main__":
    raise SystemExit(main())
