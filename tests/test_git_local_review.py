"""Real Git in a disposable fixture; production continues using isolated backend."""
import subprocess
import tempfile
import unittest
from pathlib import Path
from mcp_ssh.batch import StepResult
from mcp_ssh.git_adapter import GitAdapter
from mcp_ssh.git_workflow import GitWorkflow
from mcp_ssh.revision import snapshot
from mcp_ssh.artifacts import ArtifactStore
from mcp_ssh.capture import LogCapture


class Backend:
    def __init__(self, root, state):
        self.root=root
        self.artifact_store=ArtifactStore(state)
        self.principal,self.workspace_id="p","w"
    def run(self,argv,cwd,timeout_s):
        result=subprocess.run(argv,cwd=self.root/cwd,capture_output=True,timeout=timeout_s)
        capture=LogCapture(self.artifact_store,self.principal,self.workspace_id)
        capture.feed(0,result.stdout)
        capture.feed(1,result.stderr)
        out,err,truncated,artifacts,error=capture.finish()
        return StepResult("ok" if result.returncode==0 else "failed",result.returncode,1,out,err,truncated,artifacts,error)


class LocalReviewTests(unittest.TestCase):
    def test_review_commit_switch_and_connector_base(self):
        with tempfile.TemporaryDirectory() as d:
            root=Path(d)/"repo"; root.mkdir()
            state=Path(d)/"state";state.mkdir(mode=0o700)
            adapter=GitAdapter(Backend(root,state))
            adapter.command("init","-b","main")
            (root/"a.txt").write_text("original\n")
            (root/".gitignore").write_text("ignored.txt\n")
            adapter.command("add","-A")
            adapter.command("-c","user.name=Test","-c","user.email=test@example.org","commit","-m","base")
            base=adapter.head()
            adapter.branch("feature")
            (root/"a.txt").write_text("changed\n")
            (root/"new.txt").write_text("".join(f"line {i:04d} test content\n" for i in range(250)))
            (root/"ignored.txt").write_text("ignore")
            flow=GitWorkflow(adapter,lambda *args:True)
            def call(action,payload):
                return flow.run("p","w",root,dict(action=action,payload=payload,expected_revision=snapshot(root)))
            revision=snapshot(root)
            review=call("review",{"base_head":base})
            self.assertEqual(review["status"],"ok",review)
            self.assertIn("new file mode",review["data"]["diff"])
            self.assertIn("line 0249",review["data"]["diff"])
            self.assertNotIn("ignored.txt",review["data"]["diff"])
            self.assertIsNone(review["data"]["remote_head"])
            self.assertEqual(snapshot(root),revision)
            self.assertEqual(call("switch",{"name":"main"})["summary"],"DIRTY_WORKTREE")
            data={"base_head":base,"message":"reviewed","review_id":review["data"]["review_id"]}
            (root/"a.txt").write_text("later\n")
            self.assertEqual(call("commit",data)["summary"],"STALE_REVIEW")
            (root/"a.txt").write_text("changed\n")
            outcome=call("commit",data)
            self.assertEqual(outcome["status"],"ok",outcome)
            self.assertEqual(adapter.review_diff(base),review["data"]["diff"])
            self.assertEqual(call("switch",{"name":"main"})["status"],"ok")
            self.assertEqual(adapter.head(),base)
            self.assertEqual((root/"ignored.txt").read_text(),"ignore")
            self.assertEqual(call("switch",{"name":"feature"})["status"],"ok")
            self.assertTrue((root/"new.txt").is_file())
            (root/"secret.txt").write_text("password=abc123\n")
            self.assertEqual(call("review",{})["summary"],"DIFF_HASH_OR_REDACTION_FAILED")
