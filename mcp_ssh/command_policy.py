"""Workspace command policy. Not a sandbox; execution requires isolated backend."""
from dataclasses import dataclass, replace
import shutil
from pathlib import PurePosixPath

GROUPS = {
    "shell": frozenset({"bash", "sh"}),
    "python": frozenset("python python3 pytest".split()),
    "rust": frozenset("cargo rustc rustfmt".split()),
    "javascript": frozenset("node npm npx".split()),
    "native": frozenset("gcc g++ clang clang++ make cmake ninja".split()),
    "jvm": frozenset("java javac kotlinc gradle".split()),
    "inspection": frozenset("rg grep find ls cat head tail wc pwd df free uname".split()),
    "postgresql": frozenset({"psql", "pg_isready"}),
    "security": frozenset({"gitleaks"}),
    "git_read": frozenset({"git"}),
}
USER_APPROVABLE = (frozenset().union(*GROUPS.values()) - {"git", "bash", "sh"}) | frozenset(
    "awk sed sort uniq cut tr diff cmp jq file stat sha256sum tar gzip unzip zip tee".split())

def available_for_approval(command):
    return command in USER_APPROVABLE and shutil.which(command, path="/usr/bin:/bin") is not None

GIT_READ = frozenset("status diff log show rev-parse ls-files".split())

class PolicyDenied(ValueError):
    pass

@dataclass(frozen=True)
class CommandPolicy:
    groups: frozenset[str]
    executables: frozenset[str]  # trusted backend inventory, not caller supplied

    approved: frozenset[str] = frozenset()  # exact execute-only grants

    def with_approved(self, commands):
        return replace(self, approved=frozenset(c for c in commands if available_for_approval(c)))

    def check(self, argv):
        if not argv or any(not isinstance(a, str) or "\x00" in a for a in argv):
            raise PolicyDenied("invalid argv")
        command = argv[0]
        if not self.groups <= GROUPS.keys():
            raise PolicyDenied("unknown policy group")
        allowed = set().union(*(GROUPS[g] for g in self.groups))
        if (command not in allowed or command not in self.executables) and command not in self.approved:
            raise PolicyDenied("command unavailable or denied")
        if command == "git" and (len(argv) < 2 or argv[1] not in GIT_READ):
            raise PolicyDenied("git mutation requires git service")
        if command == "git" and any(a.startswith(("--ext-diff", "--textconv", "--output", "--exec", "--open-files-in-pager")) for a in argv[2:]):
            raise PolicyDenied("git external execution/output option denied")
        if command == "find" and any(a in {"-exec", "-execdir", "-ok", "-okdir", "-delete", "-fprint", "-fprint0", "-fprintf", "-fls"} for a in argv[1:]):
            raise PolicyDenied("find mutation/execution denied")
        return tuple(argv)


@dataclass(frozen=True)
class GlobalCommandPolicy:
    """Opt-in static policy. Git stays under existing repository authorization."""
    revision: str
    policy: CommandPolicy

    @classmethod
    def from_config(cls, value):
        if not isinstance(value, dict) or set(value) != {"revision", "groups", "executables"}:
            raise ValueError("invalid global command policy fields")
        revision = value["revision"]
        if not isinstance(revision, str) or not 1 <= len(revision) <= 128:
            raise ValueError("global policy revision required")
        for key in ("groups", "executables"):
            if not isinstance(value[key], list) or not all(isinstance(v, str) for v in value[key]):
                raise ValueError("invalid global policy list")
        groups, executables = map(frozenset, (value["groups"], value["executables"]))
        if not groups <= GROUPS.keys() - {"git_read"}:
            raise ValueError("invalid global policy group")
        if not executables <= set().union(*(GROUPS[g] for g in groups)):
            raise ValueError("unknown or non-global executable")
        return cls(revision, CommandPolicy(groups, executables))

    def for_workspace(self, legacy):
        # Preserve Git eligibility; publishing and remote target are unchanged.
        if "git_read" in legacy.groups and "git" in legacy.executables:
            return CommandPolicy(self.policy.groups | {"git_read"}, self.policy.executables | {"git"})
        return self.policy
