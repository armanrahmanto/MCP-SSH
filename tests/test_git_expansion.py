"""Real disposable Git fixture for V3's additive workflow."""
import tempfile
import unittest
from pathlib import Path

from mcp_ssh.contracts import ContractError, validate_request
from mcp_ssh.git_service import GitService
from mcp_ssh.command_policy import CommandPolicy
from mcp_ssh.registry import Registry, Workspace
from mcp_ssh.replay import ReplayLedger
from mcp_ssh.git_adapter import GitAdapter
from mcp_ssh.revision import snapshot
from test_git_local_review import Backend


class GitExpansionTests(unittest.TestCase):
    def test_exact_branch_fast_forward_tags_and_refs(self):
        with tempfile.TemporaryDirectory() as tmp:
            root=Path(tmp)/"work";root.mkdir()
            state=Path(tmp)/"state";state.mkdir(mode=0o700)
            git=GitAdapter(Backend(root,state))
            git.command("init","-b","main")
            def commit(value):
                (root/"file").write_text(value)
                git.command("add","file")
                git.command("-c","user.name=Test","-c","user.email=test@example.org","commit","-m",value)
                return git.head()
            base=commit("base")
            feature=commit("second")
            ledger_dir=Path(tmp)/"ledger";ledger_dir.mkdir(mode=0o700)
            locks=Path(tmp)/"locks";locks.mkdir(mode=0o700)
            policy=CommandPolicy(frozenset({"git_read"}),frozenset({"git"}))
            registry=Registry({"w":Workspace(root,frozenset({"p"}),policy)})
            flow=GitService(registry,ReplayLedger(ledger_dir),locks,lambda *a:git,lambda *a:True)
            request_number=0
            def call(action,payload):
                nonlocal request_number
                request_number+=1
                req=dict(version="1.0", workspace_id="w", request_id=f"test-{request_number}",action=action,payload=payload)
                if action!="refs":
                    req["expected_revision"]=snapshot(root)
                validate_request("git",req)
                return flow.run("p","git",req)
            unchanged=snapshot(root)
            self.assertEqual(call("branch",{"name":"missing","base_head":"0"*40})["summary"],"COMMIT_NOT_FOUND")
            self.assertEqual(snapshot(root),unchanged)
            self.assertEqual(call("branch",{"name":"integration","base_head":base})["status"],"ok")
            self.assertEqual(git.head(),base)
            (root/"untracked").write_text("keep")
            self.assertEqual(call("merge",{"target_head":feature})["summary"],"DIRTY_WORKTREE")
            self.assertEqual((root/"untracked").read_text(),"keep")
            (root/"untracked").unlink()
            self.assertEqual(call("merge",{"target_head":feature})["data"],{"head":feature,"fast_forward":True})
            self.assertEqual((root/"file").read_text(),"second")
            self.assertEqual(call("tag",{"name":"v1.0","target_head":feature})["status"],"ok")
            before=snapshot(root)
            self.assertEqual(call("tag",{"name":"v1.0","target_head":base})["summary"],"TAG_REFUSED")
            self.assertEqual(snapshot(root),before)
            self.assertEqual(call("refs",{"kind":"tags"})["data"]["entries"],[{"name":"v1.0","oid":feature}])
            self.assertTrue(call("refs",{"kind":"branches","limit":1})["data"]["more"])
            self.assertEqual(call("refs",{"kind":"branches","prefix":"inte"})["data"]["entries"],[{"name":"integration","oid":feature}])
            self.assertEqual(snapshot(root),before)
            self.assertEqual(call("branch",{"name":"diverged","base_head":base})["status"],"ok")
            different=commit("different")
            before=snapshot(root)
            self.assertEqual(call("merge",{"target_head":feature})["summary"],"NON_FAST_FORWARD")
            self.assertEqual(git.head(),different)
            self.assertEqual(snapshot(root),before)
            with self.assertRaises(ContractError):
                validate_request("git",dict(version="1.0",workspace_id="w",request_id="bad",action="fetch",
                                             expected_revision=before,payload={"expected_remote_head":"x"*40,"url":"somewhere"}))
