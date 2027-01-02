"""Action-specific response checks; failures may carry partial evidence."""
import json
from pathlib import Path
from jsonschema import Draft202012Validator
from .contracts import ContractError, validate_response

SCHEMAS = json.loads((Path(__file__).resolve().parents[1] / "schemas/response-data.json").read_text())

def validate_action_response(tool, action, response):
    validate_response(response)
    try:
        schema = SCHEMAS[tool][action]
    except KeyError:
        raise ContractError("unknown response action") from None
    data = response["data"]
    status = response["status"]
    if status in ("failed", "denied", "conflict") and not data:
        return
    if not Draft202012Validator(schema).is_valid(data):
        raise ContractError("invalid action response data")
    if tool in ("execute", "validate") and action == "run":
        if status == "accepted" and not data.get("job_id"):
            raise ContractError("accepted execution requires job id")
        if status == "ok" and not (tool == "validate" and data.get("reused") is True and data.get("receipt") and response["summary"] == "VALIDATION_REUSED") and (not data.get("steps") or any(s["status"] != "ok" or s["exit_code"] != 0 for s in data["steps"])):
            raise ContractError("successful execution requires successful steps")
    if tool == "git" and status == "ok" and action not in ("status","sync","refs","development_status","finalize","reconcile"):
        required = {"review": "review_id", "branch": "head", "switch": "head", "commit": "committed", "push": "pushed", "publish": "pushed", "fetch":"ref", "merge":"head", "tag":"tag"}[action]
        if not data.get(required) or (action == "publish" and not data.get("committed")):
            raise ContractError("missing git success evidence")
    if tool == "git" and action == "reconcile" and status == "ok" and not data.get("head"):
        raise ContractError("missing reconciled head")
    if tool == "git" and action == "finalize" and status == "ok":
        if response["summary"] == "PUBLICATION_BUNDLE_READY":
            if not (data.get("bundle_sha256") and data.get("validation",{}).get("valid") and (data.get("bundle") or response["artifacts"])):
                raise ContractError("missing publication bundle evidence")
        elif not data.get("committed"):
            raise ContractError("missing finalization commit evidence")
    if tool == "patch" and status == "ok" and data["rollback"] != "not_needed":
        raise ContractError("successful patch cannot report rollback")

