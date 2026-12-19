import tempfile
import unittest
from pathlib import Path
from hashlib import sha256
from mcp_ssh.patch import apply_edits
from mcp_ssh.revision import snapshot
from mcp_ssh.batch import StepResult
from mcp_ssh.command_policy import CommandPolicy
from test_contract import request

class Backend:
    def run(self,*args):
        return StepResult("failed",1,1)

class PatchTests(unittest.TestCase):
    def test_edit_and_rollback(self):
        with tempfile.TemporaryDirectory() as d:
            root=Path(d)
            (root/"a.py").write_text("old")
            payload={"edits":{"a.py":"new","b.py":"new"},"expected_hashes":{"a.py":sha256(b"old").hexdigest(),"b.py":None},"validation_profile":"test"}
            req=request("apply",payload,True)
            req["expected_revision"]=snapshot(root)
            policy=CommandPolicy(frozenset({"python"}),frozenset({"python3"}))
            result=apply_edits(root,req,policy,Backend(),{"test":[{"argv":["python3","-V"]}]})
            self.assertEqual(result["rollback"],"completed")
            self.assertEqual((root/"a.py").read_text(),"old")
            self.assertFalse((root/"b.py").exists())
            del payload["validation_profile"]
            self.assertEqual(apply_edits(root,req,policy,Backend(),{})["status"],"ok")
            self.assertEqual((root/"a.py").read_text(),"new")
