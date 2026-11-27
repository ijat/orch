"""The shared base of the project-agent tests: a scratch environment that never reaches the real Luneterm, Claude Code's
session registry, the agent-docs store or the user's git config. Neutral fixtures only.

LUNETERM_BIN is a copy of fake_luneterm.py (when that file exists) run by this Python, else a file that is missing.
ORCH_USAGE_HOME is a scratch Claude home whose sessions/ is a copy of fixtures/sessions/ (when that exists), else empty.
"""
import os
import shutil
import subprocess
import sys
from unittest import mock

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, HERE)
sys.path.insert(0, os.path.join(os.path.dirname(os.path.dirname(HERE)), "plugin", "bin"))

import test_core as core  # noqa: E402

FAKE_LUNETERM = os.path.join(HERE, "fake_luneterm.py")
SESSIONS_FIXTURE = os.path.join(HERE, "fixtures", "sessions")
INSTANCE = "pa-test-instance-0001"
TAB_ID = "1"
# Removed from the runner's environment (with every LUNETERM_* and GIT_*) before a test's own values go in.
SCRUB = ("ORCH_PROJECT_AGENT", "ORCH_DATA", "ORCH_CLAUDE_HOME", "ORCH_USAGE_STATE", "AGENTDOCS_STORE",
         "XDG_CONFIG_HOME")
GITCONFIG = "[user]\n\tname = Test\n\temail = t@example.com\n[commit]\n\tgpgsign = false\n[init]\n\tdefaultBranch = main\n"


def uid(n):
    """The n-th made-up session id."""
    return "00000000-0000-4000-8000-%012d" % n


def aid(n):
    """The n-th made-up agent id."""
    return "pa-%012x" % n


def owner(session_id, agent_id=None, repo_root="/tmp/x/main", since="2026-03-01T10:00:00Z"):
    return {"session_id": session_id, "repo_root": repo_root, "agent_id": agent_id, "since": since}


def record(n, **fields):
    """A valid record for agent aid(n), session uid(1000 + n); `fields` replace its keys."""
    rec = {"v": 1, "id": aid(n), "repo_root": "/tmp/x/repo%d" % n, "task": "general", "session_id": uid(1000 + n),
           "name": "repo%d: general" % n, "origin": "opened", "cwd": "/tmp/x/repo%d" % n, "worktree": None,
           "root": {"session_id": uid(1), "repo_root": "/tmp/x/main"},
           "terminal": {"kind": "luneterm", "instance": INSTANCE, "tab_id": n + 1, "group": "orch: main",
                        "prev_group": None, "by_orch": True},
           "owners": [owner(uid(1))], "state": "idle", "state_at": "2026-03-01T10:00:00Z", "question": None,
           "user_input_at": None, "served_at": None, "compacted_at": None, "closed_reason": None,
           "close_blocked": None}
    rec.update(fields)
    return rec


class PABase(core.Base):
    PROJECT_AGENTS = "auto"    # the setting each test starts with; None leaves it unset

    def setUp(self):
        core.Base.setUp(self)
        self.tmp = os.path.realpath(self.tmp)    # git reports real paths
        self.home = os.path.join(self.tmp, "home")
        self.root = os.path.join(self.home, ".claude", "orchestrations")
        self.luneterm = os.path.join(self.tmp, "bin", "luneterm")
        os.makedirs(os.path.dirname(self.luneterm))
        if os.path.exists(FAKE_LUNETERM):
            self._install_fake()
        self.usage_home = os.path.join(self.tmp, "claude")
        sessions = os.path.join(self.usage_home, "sessions")
        if os.path.isdir(SESSIONS_FIXTURE):
            shutil.copytree(SESSIONS_FIXTURE, sessions)
        else:
            os.makedirs(sessions)
        gitconfig = os.path.join(self.tmp, "gitconfig")
        with open(gitconfig, "w", encoding="utf-8", newline="\n") as fh:
            fh.write(GITCONFIG)
        self.env.update({"HOME": self.home, "ORCH_DIR": self.root, "LUNETERM_BIN": self.luneterm,
                         "LUNETERM_INSTANCE": INSTANCE, "LUNETERM_TAB_ID": TAB_ID,
                         "ORCH_USAGE_HOME": self.usage_home, "GIT_CONFIG_GLOBAL": gitconfig,
                         "GIT_CONFIG_NOSYSTEM": "1"})
        # The whole test, library calls included, runs in this environment.
        patcher = mock.patch.dict(os.environ)
        patcher.start()
        self.addCleanup(patcher.stop)
        for name in list(os.environ):
            if name in SCRUB or name.startswith(("LUNETERM_", "GIT_")):
                del os.environ[name]
        os.environ.update(self.env)
        self.assertTrue(os.environ["LUNETERM_BIN"].startswith(self.tmp + os.sep),
                        "LUNETERM_BIN is not under the test's temp dir")
        if self.PROJECT_AGENTS is not None:
            self.ok("setting", "set", "project_agents", self.PROJECT_AGENTS)

    def _install_fake(self):
        with open(FAKE_LUNETERM, "rb") as fh:
            body = fh.read()
        if body.startswith(b"#!"):
            body = body.partition(b"\n")[2]
        with open(self.luneterm, "wb") as fh:
            fh.write(b"#!" + os.fsencode(sys.executable) + b"\n" + body)
        os.chmod(self.luneterm, 0o755)

    def need_fake(self):
        """Skip a test that runs the fake `luneterm` where there is none to run."""
        if os.name == "nt":
            self.skipTest("the fake luneterm is a #! script, which Windows cannot run")
        if not os.path.isfile(self.luneterm):
            self.skipTest("tests/python/fake_luneterm.py is not there")

    def git(self, cwd, *args):
        res = subprocess.run(["git", "-C", cwd] + list(args), stdout=subprocess.PIPE, stderr=subprocess.PIPE,
                             encoding="utf-8", errors="replace")
        if res.returncode != 0:
            raise AssertionError("git %s failed: %s%s" % (" ".join(args), res.stdout, res.stderr))
        return res.stdout.strip()

    def make_repo(self, name="proj"):
        """A git repo with one commit on `main`; returns its real path."""
        path = os.path.join(self.tmp, name)
        os.makedirs(path)
        self.git(path, "init", "-q", "-b", "main")
        with open(os.path.join(path, "a.txt"), "w", encoding="utf-8", newline="\n") as fh:
            fh.write("one\n")
        self.git(path, "add", "a.txt")
        self.git(path, "commit", "-q", "-m", "first")
        return path
