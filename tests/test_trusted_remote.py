import subprocess
import tempfile
import unittest
from pathlib import Path

from mcp_ssh.trusted_remote import RemoteTarget, TrustedRemote


def git(root, *args):
    return subprocess.check_output(["git", "-c", "user.name=Test", "-c", "user.email=test@example.org", *args],
                                   cwd=root, stderr=subprocess.DEVNULL, text=True).strip()


class LocalAdapter:
    # Real Git in disposable fixture; the production backend remains sandboxed.
    def __init__(self, root):
        self.root = root

    def command(self, *args):
        return git(self.root, *args)

    def head(self):
        return self.command("rev-parse", "HEAD")

    def status(self):
        return dict(head=self.head(),branch=self.command("rev-parse","--abbrev-ref","HEAD"),
                    dirty=bool(self.command("--no-optional-locks","status","--porcelain")))


class LocalRemote(TrustedRemote):
    def _git(self, root, *args, **kwargs):
        # Only tests substitute a local bare Git repository for HTTPS transport.
        return super()._git(root, *(str(self.fixture) if a == self.target.url else a for a in args), **kwargs)


class TrustedRemoteTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        root = Path(self.tmp.name)
        self.work, self.remote, self.state = (root / n for n in ("work", "remote", "state"))
        for p in (self.work, self.remote, self.state):
            p.mkdir(mode=0o700)
        git(self.work, "init", "-b", "main")
        git(self.remote, "init", "--bare")
        self.old = self.commit("first")
        git(self.work, "push", str(self.remote), "main")
        self.new = self.commit("second")
        self.publisher = LocalRemote(RemoteTarget("https://example.org/repo.git", "main"),
                                     LocalAdapter(self.work), self.work, self.state)
        self.publisher.fixture = self.remote

    def commit(self, content):
        (self.work / "file").write_text(content)
        git(self.work, "add", "file")
        git(self.work, "commit", "-m", content)
        return git(self.work, "rev-parse", "HEAD")

    def test_publish_and_stale_remote(self):
        self.assertEqual(self.publisher.remote_head(), self.old)
        self.publisher.push(expected_remote=self.old, expected_head=self.new, expected_diff=git(self.work, "diff", self.old, self.new))
        self.assertEqual(self.publisher.remote_head(), self.new)
        self.assertFalse(list(self.state.iterdir()))
        self.assertFalse(list(self.work.glob(".mcp-publish-*")))
        with self.assertRaises(RuntimeError):
            self.publisher.push(expected_remote=self.old, expected_head=self.new, expected_diff=git(self.work, "diff", self.old, self.new))

    def test_sync_exact_remote_and_refuse_race(self):
        clone=self.work.parent/"clone"
        git(self.work.parent,"clone","-b","main",str(self.remote),str(clone))
        self.publisher.push(expected_remote=self.old,expected_head=self.new,
                            expected_diff=git(self.work,"diff",self.old,self.new))
        remote=LocalRemote(RemoteTarget("https://example.org/repo.git","main",allow_push=False),
                           LocalAdapter(clone),clone,self.state)
        remote.fixture=self.remote
        from mcp_ssh.git_adapter import SyncRejected
        with self.assertRaisesRegex(SyncRejected,"STALE_REMOTE"):
            remote.sync(expected_remote=self.old,expected_head=self.old)
        remote.sync(expected_remote=self.new,expected_head=self.old)
        self.assertEqual(git(clone,"rev-parse","HEAD"),self.new)
        self.assertEqual((clone/"file").read_text(),"second")
        self.assertFalse(list(clone.glob(".mcp-sync-*")))
        self.assertFalse(list(self.state.iterdir()))
        remote.sync(expected_remote=self.new,expected_head=self.new)
        with self.assertRaises(PermissionError):
            remote.push(expected_remote=self.new,expected_head=self.new,expected_diff="")

    def test_fetch_approved_base_preserves_dirty_feature_and_rejects_stale(self):
        clone=self.work.parent/"fetch-clone"
        git(self.work.parent,"clone","-b","main",str(self.remote),str(clone))
        git(clone,"switch","-c","feature")
        (clone/"file").write_text("local edit")
        (clone/"new").write_text("untracked")
        self.publisher.push(expected_remote=self.old,expected_head=self.new,
                            expected_diff=git(self.work,"diff",self.old,self.new))
        remote=LocalRemote(RemoteTarget("https://example.org/repo.git","main",allow_push=False),
                           LocalAdapter(clone),clone,self.state)
        remote.fixture=self.remote
        from mcp_ssh.git_adapter import SyncRejected
        with self.assertRaisesRegex(SyncRejected,"STALE_REMOTE"):
            remote.fetch(expected_remote=self.old)
        ref=remote.fetch(expected_remote=self.new)
        self.assertEqual(ref,"refs/mcp/approved-base")
        self.assertEqual(git(clone,"rev-parse",ref),self.new)
        self.assertEqual(git(clone,"rev-parse","HEAD"),self.old)
        self.assertEqual(git(clone,"rev-parse","--abbrev-ref","HEAD"),"feature")
        self.assertEqual((clone/"file").read_text(),"local edit")
        self.assertEqual((clone/"new").read_text(),"untracked")
        self.assertEqual(remote.fetch(expected_remote=self.new),ref)
        self.assertFalse(list(clone.glob(".mcp-sync-*")))
        self.assertFalse(list(self.state.iterdir()))

    def test_reject_intermediate_history(self):
        third = self.commit("third")
        with self.assertRaises(RuntimeError):
            self.publisher.push(expected_remote=self.old, expected_head=third, expected_diff=git(self.work, "diff", self.old, third))
        self.assertEqual(self.publisher.remote_head(), self.old)

    def test_racing_remote(self):
        original = self.publisher._git
        def race(root, *args, **kwargs):
            if args[0] == "push":
                git(self.work, "push", str(self.remote), "main")
            return original(root, *args, **kwargs)
        self.publisher._git = race
        with self.assertRaises(RuntimeError):
            self.publisher.push(expected_remote=self.old, expected_head=self.new, expected_diff=git(self.work, "diff", self.old, self.new))
        self.assertEqual(self.publisher.remote_head(), self.new)

    def test_wrong_review_diff(self):
        with self.assertRaises(RuntimeError):
            self.publisher.push(expected_remote=self.old, expected_head=self.new, expected_diff="wrong")
        self.assertEqual(self.publisher.remote_head(), self.old)

    def test_target_configuration(self):
        for url in ("file:///tmp/a", "https://token@example.org/repo", "https://example.org/repo?token=x"):
            with self.assertRaises(ValueError):
                RemoteTarget(url, "main")
        with self.assertRaises(ValueError):
            RemoteTarget("https://example.org/repo", "main;exit")
        with self.assertRaises(PermissionError):
            LocalRemote(self.publisher.target, LocalAdapter(self.work), self.work, self.work)
