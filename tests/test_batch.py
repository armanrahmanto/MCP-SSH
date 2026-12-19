import unittest
from mcp_ssh.batch import run_batch, StepResult
from mcp_ssh.command_policy import CommandPolicy, PolicyDenied
from mcp_ssh.contracts import ContractError
from test_contract import request

class FakeBackend:
    def __init__(self):
        self.calls = []
    def run(self, argv, cwd, timeout_s):
        self.calls.append((argv,cwd,timeout_s))
        return StepResult("failed",1,1) if "fail" in argv else StepResult("ok",0,1)

class BatchTests(unittest.TestCase):
    def setUp(self):
        self.policy = CommandPolicy(frozenset({"python","git_read","inspection"}),frozenset({"python","git","ls","find"}))
        self.backend = FakeBackend()
    def run_steps(self, commands, **kwargs):
        return run_batch(request("run",{"steps":[{"argv":a} for a in commands],**kwargs},True),self.policy,self.backend)
    def test_success(self):
        status, results = self.run_steps([["python","test.py"],["git","status"]])
        self.assertEqual(status,"ok")
        self.assertEqual(len(results),2)
    def test_fail_fast(self):
        status, results = self.run_steps([["python","fail"],["ls"]])
        self.assertEqual(status,"failed")
        self.assertEqual(results[1].status,"skipped")
        self.assertEqual(len(self.backend.calls),1)
    def test_continue(self):
        status, results = self.run_steps([["python","fail"],["ls"]],fail_fast=False)
        self.assertEqual(status,"failed")
        self.assertEqual(results[1].status,"ok")
    def test_preflight(self):
        for argv in (["sudo","ls"],["/usr/bin/python"],["git","push"],["find",".","-exec","ls"],["cargo","test"]):
            with self.assertRaises(PolicyDenied):
                self.run_steps([["ls"],argv])
        self.assertEqual(self.backend.calls,[])
    def test_no_backend(self):
        with self.assertRaises(ContractError):
            run_batch(request("run",{"steps":[{"argv":["ls"]}]},True),self.policy,None)
    def test_deadline(self):
        times = iter([0,299,301])
        status, results = run_batch(request("run",{"steps":[{"argv":["ls"]},{"argv":["ls"]}]},True),self.policy,self.backend,clock=lambda:next(times))
        self.assertEqual(self.backend.calls[0][2],1)
        self.assertEqual(results[1].status,"skipped")
        self.assertEqual(status,"failed")
