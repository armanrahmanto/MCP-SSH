"""Opt-in, read-only host diagnostics; never a workspace or general shell."""
import os
import re
import selectors
import signal
import subprocess
import threading
import time
from pathlib import Path
from jsonschema import Draft202012Validator
from .artifacts import redact
from .contracts import ContractError, SCHEMA, _size, validate_response
from . import host_dependencies

COMMANDS = {
    "memory": ("/usr/bin/free", "-m"),
    "disk": ("/usr/bin/df", "-l", "-k", "--output=size,used,avail,pcent,target"),
    "uptime": ("/usr/bin/uptime",),
    "vmstat": ("/usr/bin/vmstat",),
    "processes": ("/usr/bin/ps", "-eo", "pid,ppid,pcpu,pmem,rss", "--sort=-rss"),
    "sockets": ("/usr/bin/ss", "-s"),
    "interfaces": ("/usr/sbin/ip", "-brief", "address"),
}
UNIT = r"[A-Za-z0-9][A-Za-z0-9_.@-]{0,119}\.service"
UNIT_SCHEMA = dict(type="string", pattern="^"+UNIT+"$")
PROPERTIES = dict(version={"const":"1.0"}, target={"const":"host"},
                  request_id=SCHEMA["$defs"]["workspace"]["oneOf"][0]["properties"]["request_id"],
                  action=dict(enum=["catalog","diagnose","service_status"]), payload=dict(type="object"))
PAYLOADS = {
    "catalog": dict(type="object", additionalProperties=False),
    "diagnose": dict(type="object", properties={"operations":dict(type="array",
        items=dict(enum=list(COMMANDS)), minItems=1, maxItems=len(COMMANDS), uniqueItems=True)},
        required=["operations"], additionalProperties=False),
    "service_status": dict(type="object", properties={"service":UNIT_SCHEMA},
        required=["service"], additionalProperties=False),
}
HOST_SCHEMA = dict(type="object", properties=PROPERTIES, required=list(PROPERTIES),
    additionalProperties=False, oneOf=[
        dict(properties={"action":{"const":action},"payload":payload})
        for action,payload in PAYLOADS.items()])
ADMIN_PAYLOADS = {
    "service_restart": PAYLOADS["service_status"],
    "restart_status": dict(type="object", properties={"operation_id":PROPERTIES["request_id"]},
                           required=["operation_id"], additionalProperties=False),
}
ADMIN_SCHEMA = dict(HOST_SCHEMA, properties=dict(PROPERTIES,
    action=dict(enum=list(PAYLOADS)+list(ADMIN_PAYLOADS))),
    oneOf=HOST_SCHEMA["oneOf"]+[
        dict(properties={"action":{"const":action},"payload":payload})
        for action,payload in ADMIN_PAYLOADS.items()])
EXTRA_PAYLOADS = {
    "package_status":host_dependencies.PAYLOAD,
    "package_plan":host_dependencies.PAYLOAD,
    "journal_summary":PAYLOADS["service_status"],
}
ENV = {"PATH":"/usr/bin:/usr/sbin", "LANG":"C", "LC_ALL":"C",
       "SYSTEMD_PAGER":"cat", "SYSTEMD_COLORS":"0", "SYSTEMD_PAGERSECURE":"1"}
MAX_CAPTURE = 16384
MAX_PREVIEW = 3000
TIMEOUT = 3


def trusted_executable(path):
    resolved = Path(path).resolve(strict=True)
    if not resolved.is_file() or not os.access(resolved, os.X_OK):
        raise OSError("not executable")
    for item in (resolved, *resolved.parents):
        info = item.stat()
        if info.st_uid != 0 or info.st_mode & 0o022:
            raise PermissionError("untrusted host executable")
    return str(resolved)


def capture(argv, timeout=TIMEOUT, limit=MAX_CAPTURE):
    """Return complete output or suppress it on timeout, overflow or failure."""
    deadline = time.monotonic() + timeout
    try:
        executable = trusted_executable(argv[0])
        with subprocess.Popen((executable, *argv[1:]), stdin=subprocess.DEVNULL,
                stdout=subprocess.PIPE, stderr=subprocess.DEVNULL, cwd="/",
                env=ENV, start_new_session=True) as proc:
            completed = False
            try:
                buf = bytearray()
                with selectors.DefaultSelector() as sel:
                    sel.register(proc.stdout, selectors.EVENT_READ)
                    while True:
                        remaining = deadline-time.monotonic()
                        if remaining <= 0 or not sel.select(remaining):
                            return "TIMEOUT", None
                        chunk = os.read(proc.stdout.fileno(), min(4096, limit-len(buf)+1))
                        if not chunk:
                            break
                        buf.extend(chunk)
                        if len(buf) > limit:
                            return "OUTPUT_LIMIT", None
                remaining = deadline-time.monotonic()
                if remaining <= 0:
                    return "TIMEOUT", None
                if proc.wait(timeout=remaining):
                    return "COMMAND_FAILED", None
                completed = True
                return "OK", buf.decode("utf-8", "replace")
            except subprocess.TimeoutExpired:
                return "TIMEOUT", None
            finally:
                if not completed:
                    try:
                        os.killpg(proc.pid, signal.SIGKILL)
                    except ProcessLookupError:
                        pass
                    proc.wait()
    except OSError:
        return "COMMAND_UNAVAILABLE", None


class HostDiagnostics:
    def __init__(self, principal, config):
        if not principal or not isinstance(config, dict) or not {"operations","services"} <= set(config) <= {"operations","services","restart_enabled","packages","journal_services"}:
            raise ValueError("invalid host diagnostics policy")
        self.restart_enabled = config.get("restart_enabled",False)
        if type(self.restart_enabled) is not bool:
            raise ValueError("invalid restart policy")
        base = ADMIN_SCHEMA if self.restart_enabled else HOST_SCHEMA
        packages=config.get("packages",[])
        journals=config.get("journal_services",[])
        if (not isinstance(packages,list) or len(packages)>64
                or any(not isinstance(x,str) or not re.fullmatch(host_dependencies.PACKAGE,x) for x in packages)
                or len(packages)!=len(set(packages))
                or not isinstance(journals,list) or len(journals)>32
                or any(not isinstance(x,str) or not re.fullmatch(UNIT,x) for x in journals)
                or len(journals)!=len(set(journals))):
            raise ValueError("invalid dependency or journal policy")
        self.packages,self.journals=frozenset(packages),frozenset(journals)
        extras={k:v for k,v in EXTRA_PAYLOADS.items() if self.packages and k.startswith("package_")}
        if self.journals:
            extras["journal_summary"]=EXTRA_PAYLOADS["journal_summary"]
        self.schema = dict(base,properties=dict(base["properties"],
            action=dict(enum=base["properties"]["action"]["enum"]+list(extras))),
            oneOf=base["oneOf"]+[dict(properties={"action":{"const":k},"payload":v}) for k,v in extras.items()]) if extras else base
        self.validator = Draft202012Validator(self.schema)
        ops, units = config["operations"], config["services"]
        if (not isinstance(ops,list) or any(not isinstance(x,str) or x not in COMMANDS for x in ops)
                or len(ops)!=len(set(ops)) or not isinstance(units,list) or len(units)>32
                or any(not isinstance(x,str) or not re.fullmatch(UNIT,x) for x in units)
                or len(units)!=len(set(units))):
            raise ValueError("invalid host diagnostics policy")
        self.principal, self.operations, self.services = principal, frozenset(ops), frozenset(units)
        self.lock = threading.Lock()

    def run(self, principal, request):
        _size(request, 4096)
        if not self.validator.is_valid(request):
            raise ContractError("invalid host request")
        result = dict(version="1.0", request_id=request["request_id"], status="denied",
            revision=None, summary="HOST_DENIED", diagnostics=[], artifacts=[], truncated=False,
            next_action=None, data={}, cursor=None)
        if principal != self.principal:
            return result
        action, payload = request["action"], request["payload"]
        if action == "catalog":
            result.update(status="ok",summary="ok",data={"operations":sorted(self.operations),
                                                        "services":sorted(self.services)})
            if self.packages:
                result["data"]["packages"]=sorted(self.packages)
            if self.journals:
                result["data"]["journal_services"]=sorted(self.journals)
            if self.restart_enabled:
                from . import host_admin
                try:
                    result["data"]["restart_services"] = sorted(host_admin.catalog())
                except (OSError,ValueError):
                    result["data"]["restart_services"] = []
                    result["data"]["restart_policy_unavailable"] = True
            return result
        if action in ADMIN_PAYLOADS:
            return self.admin(action,request,result)
        if action in EXTRA_PAYLOADS:
            return self.extra(action,payload,result)
        if action == "diagnose":
            if not set(payload["operations"]) <= self.operations:
                return result  # whole-batch preflight
            commands = {name:COMMANDS[name] for name in payload["operations"]}
        else:
            service = payload["service"]
            if service not in self.services:
                return result
            commands = {service:("/usr/bin/systemctl", "--no-pager", "show",
                "--property=LoadState,ActiveState,SubState,MainPID,Result,MemoryCurrent,CPUUsageNSec,TasksCurrent",
                "--", service)}
        if not self.lock.acquire(blocking=False):
            result.update(status="failed",summary="HOST_BUSY")
            return result
        try:
            readings = {}
            for name, argv in commands.items():
                code, output = capture(argv)
                if code == "OK":
                    # No argv, environment, journal, stderr or process names.
                    output = redact(output)
                    output = "".join(c for c in output if c in "\n\t" or c.isprintable())
                    if name == "processes":
                        output = "\n".join(output.splitlines()[:26])  # header + 25 largest RSS
                    if len(output.encode()) > MAX_PREVIEW:
                        code, output = "OUTPUT_LIMIT", None
                item = {"status":code}
                if output is not None:
                    item["output"] = output
                readings[name] = item
            count = sum(x["status"]=="OK" for x in readings.values())
            result.update(status="ok" if count==len(readings) else "partial" if count else "failed",
                          summary="ok" if count==len(readings) else "HOST_DIAGNOSTIC_INCOMPLETE",
                          data={"readings":readings})
            try:
                validate_response(result)
            except ContractError:
                result.update(status="failed",summary="OUTPUT_LIMIT",data={})
            return result
        finally:
            self.lock.release()

    def extra(self,action,payload,result):
        if action=="journal_summary":
            if payload["service"] not in self.journals:
                return result
            argument=payload["service"]
        else:
            if not set(payload["packages"])<=self.packages:
                return result
            argument=payload["packages"]
        if not self.lock.acquire(blocking=False):
            result.update(status="failed",summary="HOST_BUSY")
            return result
        try:
            operation=getattr(host_dependencies,action)
            status,summary,data=operation(argument,capture)
            result.update(status=status,summary=summary,data=data)
            try:
                validate_response(result)
            except ContractError:
                result.update(status="failed",summary="OUTPUT_LIMIT",data={})
            return result
        finally:
            self.lock.release()

    def admin(self,action,request,result):
        from . import host_admin
        payload=request["payload"]
        try:
            if action=="restart_status":
                data=host_admin.status(payload["operation_id"])
            else:
                service=payload["service"]
                operation_id=request["request_id"]
                if service not in host_admin.catalog():
                    return result
                try:
                    data=host_admin.submit(operation_id,service)
                except OSError:
                    data=host_admin.status(operation_id)
                    if data["state"]=="not_found":
                        data={"operation_id":operation_id,"state":"unavailable"}
                if "service" in data and data["service"]!=service:
                    data={"state":"conflict"}
            state=data["state"]
            result.update(status={"running":"accepted","ready":"ok","failed":"failed",
                "uncertain":"failed","denied":"denied","conflict":"conflict",
                "not_found":"failed","blocked":"failed","ledger_full":"failed",
                "unavailable":"failed"}[state], summary="HOST_RESTART_"+state.upper(),data=data,
                next_action="host/restart_status" if state in {"running","unavailable","uncertain"} else None)
        except (OSError,ValueError,KeyError,TypeError):
            result.update(status="failed",summary="HOST_RESTART_UNAVAILABLE",next_action="host/restart_status")
        return result
