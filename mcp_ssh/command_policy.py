"""Workspace command policy. Not a sandbox; execution requires isolated backend."""
from dataclasses import dataclass
from pathlib import PurePosixPath

GROUPS = {
    "python": frozenset("python python3 pytest".split()),
    "rust": frozenset("cargo rustc rustfmt".split()),
    "javascript": frozenset("node npm npx".split()),
    "native": frozenset("gcc g++ clang clang++ make cmake ninja".split()),
    "jvm": frozenset("java javac kotlinc gradle".split()),
    "inspection": frozenset("rg grep find ls cat head tail wc pwd df free uname".split()),
    "security": frozenset({"gitleaks"}),
    "git_read": frozenset({"git"}),
}
GIT_READ = frozenset("status diff log show rev-parse ls-files".split())

class PolicyDenied(ValueError):
    pass

@dataclass(frozen=True)
class CommandPolicy:
    groups: frozenset[str]
    executables: frozenset[str]  # trusted backend inventory, not caller supplied

    def check(self, argv):
        if not argv or any(not isinstance(a, str) or "\x00" in a for a in argv):
            raise PolicyDenied("invalid argv")
        command = argv[0]
        if not self.groups <= GROUPS.keys():
            raise PolicyDenied("unknown policy group")
        allowed = set().union(*(GROUPS[g] for g in self.groups))
        if command not in allowed or command not in self.executables:
            raise PolicyDenied("command unavailable or denied")
        if command == "git" and (len(argv) < 2 or argv[1] not in GIT_READ):
            raise PolicyDenied("git mutation requires git service")
        if command == "git" and any(a.startswith(("--ext-diff", "--textconv", "--output", "--exec", "--open-files-in-pager")) for a in argv[2:]):
            raise PolicyDenied("git external execution/output option denied")
        if command == "find" and any(a in {"-exec", "-execdir", "-ok", "-okdir", "-delete", "-fprint", "-fprint0", "-fprintf", "-fls"} for a in argv[1:]):
            raise PolicyDenied("find mutation/execution denied")
        return tuple(argv)
