"""Pure protocol validation; not an authorization or filesystem sandbox."""
import json
from pathlib import Path
from jsonschema import Draft202012Validator

SCHEMA = json.loads((Path(__file__).resolve().parents[1] / "schemas/protocol.json").read_text())
TOOLS = frozenset(SCHEMA["$defs"]) - {"response"}
MAX_REQUEST_BYTES = 256 * 1024
MAX_RESPONSE_BYTES = 32 * 1024

class ContractError(ValueError):
    pass

def _size(value, limit):
    try:
        size = len(json.dumps(value, ensure_ascii=False, allow_nan=False, separators=(",", ":")).encode("utf-8"))
    except (ValueError, TypeError, UnicodeError, RecursionError):
        raise ContractError("invalid JSON value") from None
    if size > limit:
        raise ContractError("message size limit exceeded")

def _schema(name, value):
    validator = Draft202012Validator({"$schema": SCHEMA["$schema"], "$defs": SCHEMA["$defs"], "$ref": "#/$defs/" + name})
    if not validator.is_valid(value):
        raise ContractError("schema validation failed")

def _path(value):
    if any(ord(c) < 32 or ord(c) == 127 for c in value) or "\\" in value or value.startswith("/") or any(p == ".." for p in value.split("/")):
        raise ContractError("invalid relative path")

def _execute(payload):
    for step in payload["steps"]:
        if "cwd" in step:
            _path(step["cwd"])
        if any("\x00" in arg for arg in step["argv"]):
            raise ContractError("NUL in argv")

def validate_request(tool, request):
    if tool not in TOOLS:
        raise ContractError("unknown tool")
    _size(request, MAX_REQUEST_BYTES)
    _schema(tool, request)
    payload = request["payload"]
    if tool == "workspace":
        for path in payload.get("paths", []):
            _path(path)
    elif tool == "inspect":
        for item in payload.get("ranges", []):
            _path(item["path"])
            if item["end_line"] < item["start_line"]:
                raise ContractError("reversed line range")
    elif tool == "patch":
        for path in payload["expected_hashes"]:
            _path(path)
    elif tool == "execute":
        _execute(payload)
    elif tool == "job" and request["action"] == "start" and payload["operation"] == "execute":
        _execute(payload["payload"])

def validate_response(response):
    _size(response, MAX_RESPONSE_BYTES)
    _schema("response", response)
    if response["truncated"] and not (response["cursor"] or response["artifacts"]):
        raise ContractError("truncation requires continuation or artifact")
