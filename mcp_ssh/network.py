"""Owner-configured public network probes; never grant workspace egress."""
import base64
import hashlib
import http.client
import ipaddress
import json
import os
from pathlib import Path
import re
import socket
import ssl
import subprocess
import sys
from threading import Lock
from urllib.parse import urlsplit

ALIAS = re.compile(r"[a-zA-Z0-9][a-zA-Z0-9_-]{0,63}\Z")
DOMAIN = re.compile(r"(?:[a-zA-Z0-9](?:[a-zA-Z0-9-]{0,61}[a-zA-Z0-9])?\.)+[a-zA-Z][a-zA-Z0-9-]{0,62}\Z")
LIMIT = 4096
TIMEOUT = 12
SLOT = Lock()
SCHEMA = {
    "type": "object", "additionalProperties": False,
    "required": ["version", "workspace_id", "request_id", "action", "payload"],
    "properties": {
        "version": {"const": "1.0"}, "workspace_id": {"type": "string", "minLength": 1, "maxLength": 128},
        "request_id": {"type": "string", "minLength": 1, "maxLength": 128},
        "action": {"enum": ["catalog", "probe"]}, "payload": {"type": "object"},
    },
    "oneOf": [
        {"properties": {"action": {"const": "catalog"}, "payload": {"maxProperties": 0}}},
        {"properties": {"action": {"const": "probe"}, "payload": {
            "type": "object", "required": ["endpoint"], "additionalProperties": False,
            "properties": {"endpoint": {"type": "string", "pattern": "^[a-zA-Z0-9][a-zA-Z0-9_-]{0,63}$"}}}}}
    ]
}


def endpoint(url):
    if not isinstance(url, str) or not 1 <= len(url) <= 1024 or any(not 33 <= ord(c) <= 126 for c in url):
        raise ValueError("invalid endpoint URL")
    p = urlsplit(url)
    if (p.scheme not in ("https", "wss") or not p.hostname or not DOMAIN.fullmatch(p.hostname)
            or p.username is not None or p.password is not None or p.port not in (None, 443)
            or p.fragment or "#" in url or "\\" in url or not p.path.startswith("/")):
        raise ValueError("HTTPS/WSS public endpoint on port 443 required")
    return p


def resolve_public(host):
    addresses = socket.getaddrinfo(host, 443, type=socket.SOCK_STREAM, proto=socket.IPPROTO_TCP)
    if not addresses:
        raise socket.gaierror("no addresses")
    for family, _, _, _, address in addresses:
        ip = ipaddress.ip_address(address[0])
        mapped = getattr(ip, "ipv4_mapped", None)
        ip = mapped or ip
        if (family not in (socket.AF_INET, socket.AF_INET6) or not ip.is_global or ip.is_multicast or ip.is_reserved
                or (ip.version == 6 and (ip not in ipaddress.ip_network("2000::/3") or ip.sixtofour or ip.teredo))):
            raise PermissionError("non-public address")
    return addresses


class PinnedHTTPS(http.client.HTTPSConnection):
    def __init__(self, host, addresses):
        super().__init__(host, port=443, timeout=5, context=ssl.create_default_context())
        self.addresses = addresses

    def connect(self):
        last = None
        for family, kind, proto, _, address in self.addresses:
            raw = socket.socket(family, kind, proto)
            try:
                raw.settimeout(self.timeout)
                raw.connect(address)
                self.sock = self._context.wrap_socket(raw, server_hostname=self.host)
                return
            except ssl.SSLError:
                raw.close()
                raise
            except OSError as exc:
                raw.close()
                last = exc
        raise last or OSError("no connection")


def probe(url):
    p = endpoint(url)
    con = None
    try:
        con = PinnedHTTPS(p.hostname, resolve_public(p.hostname))
        headers = {"Accept": "application/json", "Accept-Encoding": "identity", "User-Agent": "MCP-SSH-network-probe/1"}
        if p.scheme == "wss":
            key = base64.b64encode(os.urandom(16)).decode("ascii")
            headers.update({"Upgrade": "websocket", "Connection": "Upgrade",
                            "Sec-WebSocket-Version": "13", "Sec-WebSocket-Key": key})
        con.request("GET", p.path + ("?" + p.query if p.query else ""), headers=headers)
        with con.getresponse() as response:
            status = response.status
            data = {"http_status": status}
            if p.scheme == "wss":
                expected = base64.b64encode(hashlib.sha1((key + "258EAFA5-E914-47DA-95CA-C5AB0DC85B11").encode()).digest()).decode()
                upgraded = (status == 101 and response.getheader("Upgrade", "").lower() == "websocket"
                            and "upgrade" in [v.strip().lower() for v in response.getheader("Connection", "").split(",")]
                            and response.getheader("Sec-WebSocket-Accept") == expected)
                return ("OK" if upgraded else "WEBSOCKET_HANDSHAKE_FAILED"), data
            if not 200 <= status < 300:
                return "HTTP_ERROR", data
            if response.getheader("Content-Type", "").split(";")[0].strip().lower() == "application/json":
                body = response.read(LIMIT + 1)
                data["body"] = body[:LIMIT].decode("utf-8", errors="replace")
                data["body_truncated"] = len(body) > LIMIT
            return "OK", data
    except socket.gaierror:
        return "DNS_FAILURE", {}
    except PermissionError:
        return "NETWORK_ADDRESS_DENIED", {}
    except ssl.SSLError:
        return "TLS_ERROR", {}
    except TimeoutError:
        return "NETWORK_TIMEOUT", {}
    except (OSError, http.client.HTTPException):
        return "NETWORK_FAILURE", {}
    finally:
        if con is not None:
            con.close()


def run_probe(url):
    # Trusted installed stdlib worker, not project source. The parent enforces a
    # total wall deadline, including DNS and slow responses.
    try:
        p = subprocess.run([sys.executable, "-I", str(Path(__file__).resolve())],
                           input=json.dumps(url), text=True, capture_output=True,
                           cwd="/", env={"PATH": "/usr/bin:/bin"}, timeout=TIMEOUT)
        if p.returncode:
            return "NETWORK_WORKER_FAILED", {}
        code, data = json.loads(p.stdout)
        return code, data
    except subprocess.TimeoutExpired:
        return "NETWORK_TIMEOUT", {}
    except (ValueError, OSError):
        return "NETWORK_WORKER_FAILED", {}


class NetworkAccess:
    schema = SCHEMA

    def __init__(self, registry, workspaces, policy):
        from jsonschema import Draft202012Validator
        if not isinstance(policy, dict) or not policy.keys() <= workspaces.keys():
            raise ValueError("invalid network workspace policy")
        self.registry = registry
        self.policy = {}
        for workspace, entries in policy.items():
            if not isinstance(entries, dict) or len(entries) > 32:
                raise ValueError("invalid endpoint policy")
            for alias, url in entries.items():
                if not isinstance(alias, str) or not ALIAS.fullmatch(alias):
                    raise ValueError("invalid endpoint alias")
                endpoint(url)
            self.policy[workspace] = dict(entries)
        self.validator = Draft202012Validator(SCHEMA)

    def run(self, principal, request):
        self.validator.validate(request)
        result = dict(version="1.0", request_id=request["request_id"], revision=None,
                      summary="DENIED", status="denied", diagnostics=[], artifacts=[],
                      truncated=False, next_action=None, data={}, cursor=None)
        workspace = request["workspace_id"]
        try:
            self.registry.authorize(principal, workspace)
        except PermissionError:
            return result
        entries = self.policy.get(workspace)
        if entries is None:
            return result
        if request["action"] == "catalog":
            result.update(status="ok", summary="ok", data={"endpoints": {a: endpoint(u).scheme for a, u in entries.items()}})
            return result
        alias = request["payload"]["endpoint"]
        if alias not in entries:
            return result
        if not SLOT.acquire(blocking=False):
            result.update(status="failed", summary="NETWORK_BUSY")
            return result
        try:
            code, data = run_probe(entries[alias])
        finally:
            SLOT.release()
        result.update(status="ok" if code == "OK" else "failed", summary=code,
                      data=data, truncated=data.get("body_truncated", False))
        return result


if __name__ == "__main__":
    print(json.dumps(probe(json.load(sys.stdin)), ensure_ascii=True))
