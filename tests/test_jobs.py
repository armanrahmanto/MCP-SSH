import sys
import tempfile
import time
import unittest
from contextlib import closing
from pathlib import Path
from threading import Event, Timer

from mcp_ssh.batch import CANCEL_EVENT, StepResult
from mcp_ssh.changes import ChangeService
from mcp_ssh.command_policy import CommandPolicy
from mcp_ssh.dispatcher import Dispatcher
from mcp_ssh.jobs import JobService
from mcp_ssh.registry import Registry, Workspace
from mcp_ssh.replay import ReplayLedger
from mcp_ssh.resources import ResourceUnavailable
from mcp_ssh.revision import snapshot
from mcp_ssh.router import Router
from mcp_ssh.sandbox import BubblewrapBackend


class JobsTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        root = Path(self.tmp.name)
        self.work, other, locks, owner, ledger = (root / n for n in ("work", "other", "locks", "jobs", "ledger"))
        for p in (self.work, other, locks, owner, ledger):
            p.mkdir(mode=0o700)
        policy = CommandPolicy(frozenset({"inspection"}), frozenset({"ls"}))
        registry = Registry({"w": Workspace(self.work, frozenset({"p", "q"}), policy),
                             "other": Workspace(other, frozenset({"p"}), policy)})
        self.ledger = ReplayLedger(ledger)
        self.calls = []
        self.entered, self.release = Event(), Event()
        case = self

        class Backend:
            def run(self, argv, cwd, timeout_s):
                case.calls.append(argv)
                case.entered.set()
                event = CANCEL_EVENT.get()
                while not case.release.wait(.01):
                    if event is not None and event.is_set():
                        return StepResult("cancelled", None, 1)
                return StepResult("ok", 0, 1, "done")

        execution = Dispatcher(registry, self.ledger, locks, lambda *a: Backend())
        changes = ChangeService(registry, self.ledger, locks, lambda *a: Backend(),
                                {"w": {"unit": [{"argv": ["ls"]}]}})
        self.args = (registry, self.ledger, locks, owner, execution, changes)
        self.steps = root/"steps"
        self.steps.mkdir()
        (self.steps/"cgroup.procs").write_text("")
        self.jobs = JobService(*self.args, delegated_root=self.steps)
        self.addCleanup(self.cleanup_jobs)
        self.router = Router(None, execution, changes, jobs=self.jobs)
        self.revision = snapshot(self.work)

    def cleanup_jobs(self):
        self.release.set()
        with self.jobs.mutex:
            active = self.jobs.active
        if active:
            active[2].join(3)
        self.jobs.close()

    def req(self, action, payload, id, *, workspace="w", revision=None):
        req = dict(version="1.0", workspace_id=workspace, request_id=id, action=action, payload=payload)
        if action in ("start", "cancel"):
            req["expected_revision"] = revision or self.revision
        return req

    def start(self, id="start"):
        req = self.req("start", {"operation": "execute", "payload": {"steps": [{"argv": ["ls"]}, {"argv": ["ls"]}], "fail_fast": False}}, id)
        result = self.jobs.run("p", "job", req)
        self.assertEqual(result["status"], "accepted")
        self.assertTrue(self.entered.wait(2))
        return req, result, {"job_id": result["data"]["job_id"]}

    def wait_result(self, payload):
        deadline = time.monotonic() + 3
        while time.monotonic() < deadline:
            result = self.jobs.run("p", "job", self.req("result", payload, "result"))
            if result["status"] != "accepted":
                return result
            time.sleep(.01)
        self.fail("job did not finish")

    def test_success_replay_isolation_and_restart(self):
        req, accepted, payload = self.start()
        self.assertEqual(self.jobs.run("p", "job", req), accepted)
        changed = dict(req, payload={"operation": "validate", "payload": {"profile": "unit"}})
        self.assertEqual(self.jobs.run("p", "job", changed)["status"], "conflict")
        self.assertEqual(self.jobs.run("p", "job", dict(req, request_id="busy"))["summary"], "BUSY")
        self.assertEqual(self.jobs.run("q", "job", self.req("status", payload, "s"))["status"], "denied")
        self.assertEqual(self.jobs.run("p", "job", self.req("result", payload, "s", workspace="other"))["status"], "denied")
        with self.assertRaises(ResourceUnavailable):
            JobService(*self.args)
        self.release.set()
        result = self.wait_result(payload)
        self.assertEqual(result["data"]["state"], "succeeded")
        self.assertEqual(len(result["data"]["result"]["data"]["steps"]), 2)
        self.assertEqual(len(self.calls), 2)
        self.cleanup_jobs()
        self.jobs = JobService(*self.args, delegated_root=self.steps)
        self.assertEqual(self.jobs.run("p", "job", self.req("result", payload, "again"))["data"]["state"], "succeeded")

    def test_cancel_stops_later_steps(self):
        _, _, payload = self.start()
        wrong = self.req("cancel", payload, "wrong", revision="wrong")
        self.assertEqual(self.jobs.run("p", "job", wrong)["status"], "conflict")
        cancel = self.req("cancel", payload, "cancel")
        accepted = self.jobs.run("p", "job", cancel)
        self.assertEqual(accepted["summary"], "CANCEL_REQUESTED")
        self.assertEqual(self.jobs.run("p", "job", cancel), accepted)
        result = self.wait_result(payload)
        self.assertEqual(result["data"]["state"], "cancelled")
        steps = result["data"]["result"]["data"]["steps"]
        self.assertEqual([s["status"] for s in steps], ["cancelled", "skipped"])
        self.assertEqual(len(self.calls), 1)

    def test_stale_start_and_async_validate(self):
        stale = self.req("start", {"operation": "execute", "payload": {"steps": [{"argv": ["ls"]}]}}, "stale", revision="wrong")
        self.assertEqual(self.jobs.run("p", "job", stale)["summary"], "STALE_REVISION")
        req = dict(version="1.0", workspace_id="w", request_id="async", action="run",
                   expected_revision=self.revision, payload={"profile": "unit", "mode": "async"})
        accepted = self.router.call("p", "validate", req)
        self.assertEqual(accepted["status"], "accepted")
        self.release.set()
        result = self.wait_result({"job_id": accepted["data"]["job_id"]})
        self.assertEqual(result["data"]["state"], "succeeded")
        self.assertTrue(self.ledger.validated("p", "w", self.revision))

    def test_interrupted_jobs_not_replayed(self):
        self.jobs.close()
        with closing(self.ledger.connect()) as db, db:
            db.execute("INSERT INTO jobs VALUES (?,?,?,?,?,NULL)", ("old", "p", "w", self.revision, "running"))
        self.jobs = JobService(*self.args, delegated_root=self.steps)
        result = self.jobs.run("p", "job", self.req("result", {"job_id": "old"}, "r"))
        self.assertEqual(result["data"]["state"], "interrupted")
        self.assertEqual(result["status"], "failed")
        self.assertEqual(self.calls, [])
        child = dict(version="1.0", workspace_id="w", request_id="job.old", action="run", expected_revision=self.revision, payload={"steps":[{"argv":["ls"]}]})
        self.ledger.reserve("p","execute",child)
        payload={"job_id":"old"}
        self.assertEqual(self.jobs.run("q","job",self.req("cancel",payload,"denied"))["status"],"denied")
        self.assertEqual(self.jobs.run("p","job",self.req("cancel",payload,"stale",revision="wrong"))["summary"],"STALE_JOB_REVISION")
        (self.steps/"orphan").mkdir()
        self.assertEqual(self.jobs.run("p","job",self.req("cancel",payload,"blocked"))["summary"],"RECONCILIATION_REQUIRED")
        (self.steps/"orphan").rmdir()
        req=self.req("cancel",payload,"reconcile")
        result=self.jobs.run("p","job",req)
        self.assertEqual(result["summary"],"INTERRUPTED_RECONCILED",result)
        self.assertEqual(self.jobs.run("p","job",req),result)
        self.assertEqual(self.jobs.run("p","job",self.req("cancel",payload,"again"))["summary"],"CANCELLED")
        self.assertEqual(self.calls,[])
        with closing(self.ledger.connect()) as db:
            self.assertEqual(db.execute("SELECT response FROM requests WHERE id='job.old'").fetchone(),(None,))
            self.assertEqual(db.execute("SELECT previous_state,source FROM job_reconciliations WHERE id='old'").fetchone(),("interrupted","cancel"))

    def test_failed_job_result_paging(self):
        from mcp_ssh.replay import canonical
        from mcp_ssh.response_data import validate_action_response
        inner = dict(version="1.0", request_id="child", status="failed", revision=self.revision,
                     summary="", diagnostics=[], artifacts=[], truncated=False,
                     next_action=None, data={}, cursor=None)
        inner["summary"] = "x" * (32750 - len(canonical(inner).encode()))
        validate_action_response("execute", "run", inner)
        body = canonical(inner)
        with closing(self.ledger.connect()) as db, db:
            db.execute("INSERT INTO jobs VALUES (?,?,?,?,?,?)",
                       ("large", "p", "w", self.revision, "failed", body))
        payload = {"job_id": "large"}
        chunks = []
        while True:
            result = self.jobs.run("p", "job", self.req("result", payload, "r"))
            self.assertEqual(result["status"], "failed")
            self.assertNotIn("result", result["data"])
            chunks.append(result["data"]["result_json"])
            if result["cursor"] is None:
                break
            payload["cursor"] = result["cursor"]
        self.assertEqual("".join(chunks), body)

    def test_context_change_rejected_before_execution(self):
        from unittest.mock import patch
        req = self.req("start", {"operation": "execute", "payload": {"steps": [{"argv": ["ls"]}]}}, "context")
        with patch.object(self.jobs, "_context", side_effect=["old-context", "new-context"]):
            accepted = self.jobs.run("p", "job", req)
            self.assertEqual(accepted["status"], "accepted")
            job_id = accepted["data"]["job_id"]
            result = self.wait_result({"job_id": job_id})
        self.assertEqual(result["data"]["result"]["summary"], "CONTEXT_CHANGED")
        self.assertEqual(self.calls, [])
        with closing(self.ledger.connect()) as db:
            self.assertEqual(db.execute("SELECT context FROM job_contexts WHERE id=?", (job_id,)).fetchone()[0], "old-context")

    def test_real_process_group_cancel(self):
        # Exercise capture/kill only; no claim that the provisioned sandbox was tested.
        backend = BubblewrapBackend(self.work, executable="/bin/true")
        event = Event()
        token = CANCEL_EVENT.set(event)
        timer = Timer(.2, event.set)
        timer.start()
        start = time.monotonic()
        try:
            code = "import subprocess,sys,time; subprocess.Popen([sys.executable,'-c','import time; time.sleep(10)']); time.sleep(10)"
            result = backend._capture([sys.executable, "-c", code], 5)
            self.assertEqual(result.status, "cancelled")
            self.assertIsNone(result.exit_code)
            self.assertLess(time.monotonic() - start, 3)
        finally:
            timer.cancel()
            CANCEL_EVENT.reset(token)
