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
            (root/"large.txt").write_text("".join(f"large line {i:05d} content\n" for i in range(3000)))
            before = snapshot(root)
            large = call("review", {})
            self.assertEqual(large["status"], "ok", large)
            self.assertTrue(large["truncated"])
            self.assertEqual(large["data"]["diff"], "")
            artifact = large["artifacts"][0]
            offset, chunks = 0, []
            while offset is not None:
                chunk, offset, truncated = adapter.backend.artifact_store.read("p", "w", artifact["id"], offset)
                self.assertFalse(truncated)
                chunks.append(chunk)
            self.assertEqual(b"".join(chunks).decode(), adapter.review_diff())
            self.assertEqual(snapshot(root), before)
            with self.assertRaises(PermissionError):
                adapter.backend.artifact_store.read("other", "w", artifact["id"])
            self.assertEqual(call("commit", {"message":"large reviewed", "review_id":large["data"]["review_id"]})["status"], "ok")
            (root/"secret.txt").write_text("password=abc123\n")
            self.assertEqual(call("review",{})["summary"],"DIFF_HASH_OR_REDACTION_FAILED")
            (root/"secret.txt").unlink()
            (root/"oversize.txt").write_text("x"*300000+"\n")
            before=snapshot(root)
            self.assertEqual(call("review",{})["summary"],"DIFF_TOO_LARGE")
            self.assertEqual(snapshot(root),before)
            (root/"oversize.txt").unlink()
            (root/"encoding.txt").write_bytes(b"invalid \xff\n")
            self.assertEqual(call("review",{})["summary"],"DIFF_ENCODING_UNSUPPORTED")
            # Only the exported large review remains; internal Git captures are freed.
            with adapter.backend.artifact_store.connect() as db:
                self.assertEqual(db.execute("SELECT COUNT(*) FROM logs").fetchone()[0],1)

    def test_manifest_large_diff_selective_review_and_commit(self):
        with tempfile.TemporaryDirectory() as d:
            root=Path(d)/"repo"; root.mkdir()
            state=Path(d)/"state"; state.mkdir(mode=0o700)
            adapter=GitAdapter(Backend(root,state))
            adapter.command("init","-b","main")
            (root/"a.txt").write_text("original\n")
            (root/"old.txt").write_text("rename me\n")
            (root/"remove.txt").write_text("remove me\n")
            adapter.command("add","-A")
            adapter.command("-c","user.name=Test","-c","user.email=test@example.org","commit","-m","base")
            base=adapter.head()
            (root/"a.txt").write_text("changed\n")
            (root/"old.txt").rename(root/"new.txt")
            (root/"remove.txt").unlink()
            (root/"large.txt").write_text("x"*300000+"\n")
            flow=GitWorkflow(adapter,lambda *args:True)
            def call(action,payload):
                return flow.run("p","w",root,dict(action=action,payload=payload,expected_revision=snapshot(root)))
            revision=snapshot(root)
            self.assertEqual(call("review",{})["summary"],"DIFF_TOO_LARGE")
            review=call("review",{"format":"manifest"})
            self.assertEqual(review["status"],"ok",review)
            self.assertEqual(snapshot(root),revision)
            selected=call("review",{"format":"manifest","paths":["a.txt"]})
            self.assertEqual(selected["status"],"ok",selected)
            self.assertEqual(selected["data"]["review_id"],review["data"]["review_id"])
            self.assertIn("changed",selected["data"]["diff"])
            self.assertNotIn("large.txt",selected["data"]["diff"])
            data={"message":"manifest reviewed","review_id":review["data"]["review_id"]}
            (root/"a.txt").write_text("later\n")
            self.assertEqual(call("commit",data)["summary"],"STALE_REVIEW")
            (root/"a.txt").write_text("changed\n")
            denied=GitWorkflow(adapter,lambda *args:False).run("p","w",root,dict(action="commit",payload=data,expected_revision=snapshot(root)))
            self.assertEqual(denied["summary"],"VALIDATION_REQUIRED")
            outcome=call("commit",data)
            self.assertEqual(outcome["status"],"ok",outcome)
            self.assertEqual((root/"large.txt").stat().st_size,300001)
            self.assertEqual(adapter.head()!=base,True)
            (root/"secret.txt").write_text("password" + "=" + "fixture-value\n")
            blocked=call("review",{"format":"manifest"})
            self.assertEqual(blocked["status"],"ok",blocked)
            result=call("commit",{"message":"blocked","review_id":blocked["data"]["review_id"]})
            self.assertNotEqual(result["status"],"ok",result)
