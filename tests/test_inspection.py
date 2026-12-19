import tempfile
import unittest
from pathlib import Path
from mcp_ssh.inspection import query,read_source,inspect_request
from mcp_ssh.registry import Registry,Workspace
from mcp_ssh.command_policy import CommandPolicy
from test_contract import request

class InspectionTests(unittest.TestCase):
    def test_batch_read_search_and_scope(self):
        with tempfile.TemporaryDirectory() as directory:
            root=Path(directory)
            (root/"a.py").write_text("def foo():\n    return 1\n")
            (root/"b.rs").write_text("fn foo() {}\n")
            (root/"link.py").symlink_to("/etc/passwd")
            (root/".env").write_text("secret")
            registry=Registry({"demo":Workspace(root,frozenset({"p"}),CommandPolicy(frozenset(),frozenset()))})
            req=request("query",{"ranges":[{"path":"a.py","start_line":1,"end_line":2}],"symbols":["foo"]})
            result=inspect_request(registry,"p",req)["matches"]
            self.assertEqual(len(result),3)
            self.assertEqual(result[0]["end_line"],2)
            self.assertEqual({x["path"] for x in result},{"a.py","b.rs"})
            with self.assertRaises(PermissionError):
                inspect_request(registry,"other",req)
            with self.assertRaises(OSError):
                read_source(root,"link.py")
            with self.assertRaises(PermissionError):
                read_source(root,".env")
