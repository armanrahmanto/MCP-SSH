import tempfile
import unittest
from pathlib import Path
from mcp_ssh.git_adapter import GitAdapter
from test_git_local_review import Backend

class Phase2PublicationTests(unittest.TestCase):
    def setUp(self):
        tmp=tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root=Path(tmp.name)/"repo"
        self.root.mkdir()
        state=Path(tmp.name)/"state"
        state.mkdir(mode=0o700)
        self.git=GitAdapter(Backend(self.root,state))
        self.git.command("init","-b","main")
        self.file=self.root/"file.txt"
        self.file.write_text("base")
        self.base=self.commit()

    def commit(self):
        self.git.command("add","-A")
        self.git.command("-c","user.name=Test","-c","user.email=test@example.org","commit","-m","fixture")
        return self.git.head()

    def test_manifest_candidate_secret_and_clean_replacement(self):
        self.file.write_text("password"+"=fixture-value\n")
        manifest=self.git.manifest()
        self.assertTrue(manifest["publication_blocker"])
        self.assertTrue(any(f.get("redaction_required") for f in manifest["files"]))
        self.file.write_text("ordinary replacement")
        self.assertFalse(self.git.manifest()["publication_blocker"])

    def test_redacted_manifest_response_contract(self):
        from jsonschema import Draft202012Validator
        from mcp_ssh.response_data import SCHEMAS
        from mcp_ssh.git_workflow import GitWorkflow

        self.file.write_text("password"+"=fixture-value\n")
        manifest=GitWorkflow.manifest_summary(self.git.manifest())
        self.assertTrue(manifest["publication_blocker"])
        self.assertTrue(any(f.get("redaction_blob")=="candidate" for f in manifest["files"]))
        for action in ("review","development_status","finalize"):
            schema=SCHEMAS["git"][action]["properties"]["manifest"]
            validator=Draft202012Validator(schema)
            validator.validate(manifest)
            manifest["files"][0]["unexpected"]=True
            self.assertFalse(validator.is_valid(manifest))
            del manifest["files"][0]["unexpected"]

    def test_reconcile_identical_and_preserve_local_changes(self):
        self.file.write_text("target")
        target=self.commit()
        self.git.command("reset","--hard",self.base)
        self.file.write_text("local")
        self.assertFalse(self.git.reconcile_identical(target))
        self.assertEqual(self.file.read_text(),"local")
        self.assertEqual(self.git.head(),self.base)
        self.file.write_text("target")
        self.git.command("add","file.txt")
        self.assertFalse(self.git.reconcile_identical(target))
        self.git.command("reset","--mixed",self.base)
        self.assertTrue(self.git.reconcile_identical(target))
        self.assertEqual(self.git.head(),target)
        self.assertEqual(self.file.read_text(),"target")
