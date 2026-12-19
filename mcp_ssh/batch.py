"""Deterministic batch orchestration. No direct host subprocess fallback."""
from dataclasses import dataclass
from contextvars import ContextVar
from time import monotonic
from typing import Protocol
from .command_policy import CommandPolicy
from .contracts import validate_request, ContractError

CANCEL_EVENT = ContextVar("cancel_event", default=None)

@dataclass(frozen=True)
class StepResult:
    status: str
    exit_code: int | None
    duration_ms: int
    stdout: str = ""
    stderr: str = ""
    truncated: bool = False
    artifacts: tuple = ()
    log_error: bool = False

class IsolatedBackend(Protocol):
    def run(self, argv: tuple[str, ...], cwd: str, timeout_s: float) -> StepResult: ...

def run_batch(request, policy: CommandPolicy, backend: IsolatedBackend, *, deadline_s=300, clock=monotonic):
    """Internal core only. Caller must authenticate, lock, check revision and provide sandbox."""
    validate_request("execute", request)
    payload = request["payload"]
    if payload.get("mode", "sync") != "sync":
        raise ContractError("async requires job service")
    if backend is None or deadline_s <= 0 or deadline_s > 300:
        raise ContractError("isolated backend and valid deadline required")
    steps = payload["steps"]
    # Preflight every command before any side effects.
    commands = [policy.check(step["argv"]) for step in steps]
    end = clock() + deadline_s
    failed = False
    cancelled = False
    event = CANCEL_EVENT.get()
    results = []
    for i, (step, argv) in enumerate(zip(steps, commands)):
        remaining = end - clock()
        if cancelled:
            result = StepResult("skipped", None, 0)
        elif event is not None and event.is_set():
            result = StepResult("cancelled", None, 0)
        elif (failed and payload.get("fail_fast", True)) or remaining <= 0:
            result = StepResult("skipped", None, 0)
        else:
            result = backend.run(argv, step.get("cwd", "."), min(step.get("timeout_s", 120), remaining))
            if result.status not in {"ok", "failed", "timeout", "cancelled"} or (result.status == "ok") != (result.exit_code == 0):
                raise ContractError("inconsistent backend result")
        cancelled |= result.status == "cancelled"
        failed |= result.status != "ok" or result.log_error
        results.append(result)
    return ("failed" if failed else "ok"), results
