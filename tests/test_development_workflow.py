"""One disposable Git/validation/publication/reconnect scenario; no production access."""
import hashlib
import tempfile
import unittest
from pathlib import Path

from mcp_ssh.changes import ChangeService
from mcp_ssh.context import ContextService
from mcp_ssh.command_policy import CommandPolicy
from mcp_ssh.git_adapter import GitAdapter
from mcp_ssh.git_service import GitService
from mcp_ssh.registry import Registry, Workspace
from mcp_ssh.replay import ReplayLedger, canonical
from mcp_ssh.revision import snapshot
from test_git_local_review import Backend


class CountingBackend(Backend):
    validation_runs = 0

    def run(self, argv, cwd, timeout_s):
        if tuple(argv[:2]) == ("python3", "-B"):
            self.validation_runs += 1
        return super().run(argv,cwd,timeout_s)


class DevelopmentTests(unittest.TestCase):
    def test_integrated_finalization_and_reconnect(self):
        with tempfile.TemporaryDirectory() as directory:
            root=Path(directory)/"repo"; root.mkdir()
            state=Path(directory)/"state"; state.mkdir(mode=0o700)
            locks=Path(directory)/"locks"; locks.mkdir(mode=0o700)
            ledgers=Path(directory)/"ledger"; ledgers.mkdir(mode=0o700)
            backend=CountingBackend(root,state)
            git=GitAdapter(backend)
            git.command("init","-b","main")
            (root/"a.py").write_text("value = 1\n")
            (root/"old.txt").write_text("rename me\n")
            (root/"remove.txt").write_text("remove me\n")
            git.command("add","-A")
            git.command("-c","user.name=Test","-c","user.email=test@example.org","commit","-m","base")
            base=git.head()
            git.branch("feature")
            (root/"a.py").write_text("value = 2\n")
            (root/"old.txt").rename(root/"new.txt")
            (root/"remove.txt").unlink()
            (root/"added.py").write_text("assert 2 + 2 == 4\n")
            (root/"added.py").chmod(0o755)
            revision=snapshot(root)
            policy=CommandPolicy(frozenset({"git_read","python"}),frozenset({"git","python3"}))
            registry=Registry({"w":Workspace(root,frozenset({"p"}),policy)})
            profiles={"w":{"unit":[{"argv":["python3","-B","-c","from a import value; assert value == 2"]}],"extra":[{"argv":["python3","-B","-c","assert True"]}]}}
            def services(context="config-a"):
                ledger=ReplayLedger(ledgers,validation_contexts={"w":context},required_profiles={"w":"unit"})
                changes=ChangeService(registry,ledger,locks,lambda *a:backend,profiles,defaults={"w":"unit"})
                flow=GitService(registry,ledger,locks,lambda *a:git,ledger.validated,changes=changes)
                return ledger,changes,flow
            ledger,changes,flow=services()

            def request(action,payload,identifier,mutate=True):
                req=dict(version="1.0",workspace_id="w",request_id=identifier,action=action,payload=payload)
                if mutate:
                    req["expected_revision"]=revision
                return req

            # Owner-selected default is mandatory for publication, even when another profile passes.
            extra=changes.run("p","validate",request("run",{"profile":"extra"},"extra-test"))
            self.assertEqual(extra["status"],"ok",extra)
            self.assertFalse(ledger.validated("p","w",revision))
            backend.validation_runs=0
            tested=changes.run("p","validate",request("run",{},"test-module"))
            self.assertEqual(tested["status"],"ok",tested)
            self.assertEqual(backend.validation_runs,1)
            self.assertEqual(snapshot(root),revision)
            reused=changes.run("p","validate",request("run",{},"reuse-test"))
            self.assertEqual(reused["summary"],"VALIDATION_REUSED",reused)
            self.assertEqual(backend.validation_runs,1)
            # Compare the same dirty revision using existing, batched handoff tools.
            context=ContextService(registry,locks,lambda *a:git)
            legacy=[flow.run("p","git",request("status",{},"legacy-status",False)),
                    flow.run("p","git",request("review",{"base_head":base},"legacy-review",False)),
                    context.run("p","workspace",request("inspect",{"paths":["a.py","added.py","new.txt"],"include_rules":False},"legacy-files",False))]
            self.assertTrue(all(x["status"]=="ok" for x in legacy),legacy)
            status_req=request("development_status",{"base_head":base},"status",False)
            status=flow.run("p","git",status_req)
            self.assertEqual(status["status"],"ok",status)
            self.assertTrue(status["data"]["validation"]["valid"])
            self.assertEqual(status["data"]["validation"]["selected_profile"],"unit")
            self.assertEqual(status["data"]["changed_count"],5)
            self.assertNotIn("review_id",status["data"])
            self.assertNotIn("diff",status["data"])
            payload={"base_head":base}
            final_req=request("finalize",payload,"finalize")
            bundled=flow.run("p","git",final_req)
            self.assertEqual(bundled["status"],"ok",bundled)
            self.assertTrue(bundled["data"]["validation"]["reused"])
            bundle=bundled["data"]["bundle"]
            self.assertEqual(hashlib.sha256(canonical(bundle).encode()).hexdigest(),bundled["data"]["bundle_sha256"])
            self.assertEqual(bundle["parent_commit"],base)
            self.assertEqual({x["status"] for x in bundle["files"]},{"A","M","D","R"},bundle["files"])
            self.assertEqual(next(x for x in bundle["files"] if x["path"]=="added.py")["mode"],"100755")
            self.assertEqual(backend.validation_runs,1)
            self.assertEqual(snapshot(root),revision)
            self.assertEqual(git.head(),base)

            # Replay after process reconstruction returns the same durable receipt.
            ledger,changes,flow=services()
            self.assertEqual(flow.run("p","git",final_req),bundled)
            self.assertEqual(flow.run("other","git",final_req)["status"],"denied")
            self.assertEqual(flow.run("p","git",dict(final_req,request_id="stale",expected_revision="stale"))["summary"],"STALE_REVISION")
            bad=flow.run("p","git",request("finalize",dict(payload,profile="nope"),"unknown"))
            self.assertEqual(bad["summary"],"UNKNOWN_VALIDATION_PROFILE")
            self.assertEqual(backend.validation_runs,1)
            fallback=flow.run("p","git",request("finalize",dict(payload,mode="publish"),"fallback"))
            self.assertEqual(fallback["data"]["publication_fallback"],"DIRECT_PUBLICATION_NOT_AUTHORIZED")
            self.assertEqual(fallback["data"]["bundle_sha256"],bundled["data"]["bundle_sha256"])
            self.assertEqual(backend.validation_runs,1)

            detailed=flow.run("p","git",request("development_status",{"detail":True},"detail",False))
            self.assertIn("review_id",detailed["data"])
            artifact=flow.run("p","git",request("finalize",dict(payload,artifact_only=True),"artifact"))
            self.assertEqual(artifact["status"],"ok",artifact)
            self.assertNotIn("bundle",artifact["data"])
            raw,offset,clipped=backend.artifact_store.read("p","w",artifact["artifacts"][0]["id"])
            self.assertFalse(clipped)
            self.assertIsNone(offset)
            self.assertEqual(hashlib.sha256(raw).hexdigest(),artifact["data"]["bundle_sha256"])
            self.assertEqual(artifact["data"]["bundle_sha256"],bundled["data"]["bundle_sha256"])
            # Emulate connector publication into a separate checkout using only bundle contents.
            published=Path(directory)/"published"; published.mkdir()
            ps=Path(directory)/"published-state"; ps.mkdir(mode=0o700)
            pg=GitAdapter(Backend(published,ps))
            pg.command("clone","--no-local",str(root),".")
            pg.command("switch","--detach",base)
            for item in bundle["files"]:
                if item.get("old_path"):
                    (published/item["old_path"]).unlink()
                path=published/item["path"]
                if item["status"]=="D":
                    path.unlink()
                else:
                    path.parent.mkdir(parents=True,exist_ok=True)
                    content=item["content"].encode()
                    self.assertEqual(hashlib.sha256(content).hexdigest(),item["sha256"])
                    path.write_bytes(content)
                    path.chmod(int(item["mode"],8)&0o777)
            self.assertEqual(pg.review_diff(base),git.review_diff(base))
            pg.commit("connector handoff",base=base,reviewed=git.review_diff(base))
            self.assertEqual(pg.review_diff(base),git.review_diff(base))
            self.assertEqual(pg.command("rev-parse","HEAD^").strip(),base)

            # Changing configuration invalidates evidence; exact gate still requires a test.
            ledger,changes,flow=services("config-b")
            self.assertFalse(ledger.validated("p","w",revision))
            checked=flow.run("p","git",request("finalize",payload,"config-changed"))
            self.assertEqual(checked["status"],"ok",checked)
            self.assertFalse(checked["data"]["validation"]["reused"])
            self.assertEqual(backend.validation_runs,2)
            # Real reviewed local commit; repeat request returns prior SHA.
            review=flow.run("p","git",request("review",payload,"review",False))
            commit_req=request("finalize",dict(payload,mode="commit",message="reviewed",review_id=review["data"]["review_id"]),"commit")
            committed=flow.run("p","git",commit_req)
            self.assertEqual(committed["status"],"ok",committed)
            self.assertEqual(flow.run("p","git",commit_req),committed)
            self.assertEqual(git.head(),committed["data"]["head"])
            self.assertEqual(git.command("rev-parse","HEAD^").strip(),base)
            self.assertEqual(backend.validation_runs,2)


    def test_reconcile_only_identical_and_preserve_local_files(self):
        with tempfile.TemporaryDirectory() as directory:
            root=Path(directory)/"repo"; root.mkdir()
            state=Path(directory)/"state"; state.mkdir(mode=0o700)
            locks=state/"locks"; locks.mkdir(mode=0o700)
            ledgers=state/"ledger"; ledgers.mkdir(mode=0o700)
            git=GitAdapter(Backend(root,state))
            git.command("init","-b","main")
            path=root/"a.txt"; path.write_text("old")
            git.commit("base"); base=git.head()
            git.branch("published"); path.write_text("new")
            (root/"added.txt").write_text("added")
            git.commit("published"); target=git.head()
            git.switch("main")
            git.fetcher=lambda expected_remote: "refs/heads/published"
            policy=CommandPolicy(frozenset({"git_read","python"}),frozenset({"git","python3"}))
            registry=Registry({"w":Workspace(root,frozenset({"p"}),policy)})
            ledger=ReplayLedger(ledgers)
            flow=GitService(registry,ledger,locks,lambda *a:git,ledger.validated)
            def reconcile(identifier):
                return flow.run("p","git",dict(version="1.0",workspace_id="w",request_id=identifier,
                    action="reconcile",expected_revision=snapshot(root),payload={"target_head":target}))
            path.write_text("different")
            self.assertEqual(reconcile("different")["summary"],"LOCAL_CHANGES_NOT_IDENTICAL")
            self.assertEqual(path.read_text(),"different")
            self.assertEqual(git.head(),base)
            path.write_text("new"); (root/"added.txt").write_text("added")
            git.command("add","a.txt")
            self.assertEqual(reconcile("staged")["summary"],"LOCAL_CHANGES_NOT_IDENTICAL")
            git.command("reset","--mixed",base)
            receipt=reconcile("identical")
            self.assertEqual(receipt["status"],"ok",receipt)
            self.assertEqual(git.head(),target)
            self.assertFalse(git.status()["dirty"])
            self.assertEqual(path.read_text(),"new")
            self.assertEqual((root/"added.txt").read_text(),"added")
            self.assertEqual(reconcile("again")["status"],"ok")
