"""Local Git status and sync policy without remote credentials."""
import tempfile
import unittest
from pathlib import Path
from mcp_ssh.git_workflow import GitWorkflow
from mcp_ssh.revision import snapshot

class Adapter:
    base_branch="main"
    def __init__(self):
        self.info={"head":"a"*40,"branch":"main","dirty":False,"sync_configured":True,"publish_configured":False}
        self.calls=[]
    def head(self):
        return self.info["head"]
    def status(self):
        return self.info.copy()
    def sync(self,expected_remote):
        self.calls.append(expected_remote)
        self.info["head"]=expected_remote

class GitSyncWorkflowTests(unittest.TestCase):
    def test_status_and_sync_policy(self):
        with tempfile.TemporaryDirectory() as d:
            root=Path(d)
            adapter=Adapter()
            flow=GitWorkflow(adapter,lambda *a:False)
            req=dict(action="sync",payload={"expected_remote_head":"b"*40},expected_revision=snapshot(root))
            self.assertEqual(flow.run("p","w",root,dict(action="status",payload={}))["data"]["branch"],"main")
            adapter.info["dirty"]=True
            self.assertEqual(flow.run("p","w",root,req)["summary"],"DIRTY_WORKTREE")
            adapter.info.update(dirty=False,branch="feature")
            self.assertEqual(flow.run("p","w",root,req)["summary"],"BASE_BRANCH_REQUIRED")
            adapter.info.update(branch="main",sync_configured=False)
            self.assertEqual(flow.run("p","w",root,req)["summary"],"REMOTE_NOT_CONFIGURED")
            self.assertFalse(adapter.calls)
            adapter.info["sync_configured"]=True
            self.assertEqual(flow.run("p","w",root,req)["status"],"ok")
            self.assertEqual(adapter.calls,["b"*40])
