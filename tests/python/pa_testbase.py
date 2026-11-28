"""The shared base of the project-agent tests: a scratch environment that never reaches the real Luneterm, Claude Code's
session registry, the agent-docs store or the user's git config. Neutral fixtures only.

LUNETERM_BIN is a copy of fake_luneterm.py (when that file exists) run by this Python, else a file that is missing.
ORCH_USAGE_HOME is a scratch Claude home whose sessions/ is a copy of fixtures/sessions/ (when that exists), else empty.
Windows cannot run a `#!` file: there the terminal driver's own calls of the fake go through this Python (D18), in this
process only.
"""
import os
import shutil
import subprocess
import sys
import types
from unittest import mock

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, HERE)
sys.path.insert(0, os.path.join(os.path.dirname(os.path.dirname(HERE)), "plugin", "bin"))

import test_core as core  # noqa: E402

from orchlib import terminal  # noqa: E402

FAKE_LUNETERM = os.path.join(HERE, "fake_luneterm.py")
SESSIONS_FIXTURE = os.path.join(HERE, "fixtures", "sessions")
# A made-up absolute path needs a drive on Windows (Python 3.13: `/tmp/x` alone is not absolute there).
DRIVE = "C:" if os.name == "nt" else ""
XDIR = DRIVE + "/tmp/x"    # the folder of the made-up repos and session cwds, as in fixtures/sessions/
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


def fake_argv(path):
    """The argument list that starts the fake `luneterm` at `path` from a test."""
    return [sys.executable, path] if os.name == "nt" else [path]


def _through_python(fake):
    """What `terminal` sees as `subprocess` on Windows (D18): a call whose program is `fake` is run by this Python."""
    real = subprocess.run

    def run(argv, *args, **kwargs):
        if argv[0] == fake:
            argv = fake_argv(fake) + list(argv[1:])
        return real(argv, *args, **kwargs)
    return types.SimpleNamespace(run=run, DEVNULL=subprocess.DEVNULL, TimeoutExpired=subprocess.TimeoutExpired)


def _on_a_drive(folder):
    """Give the copied session files' made-up paths a drive."""
    for name in os.listdir(folder):
        if name.endswith(".json"):
            path = os.path.join(folder, name)
            with open(path, "rb") as fh:
                data = fh.read()
            with open(path, "wb") as fh:
                fh.write(data.replace(b'"/tmp/x/', ('"%s/' % XDIR).encode("ascii")))


def owner(session_id, agent_id=None, repo_root=XDIR + "/main", since="2026-03-01T10:00:00Z"):
    return {"session_id": session_id, "repo_root": repo_root, "agent_id": agent_id, "since": since}


def record(n, **fields):
    """A valid record for agent aid(n), session uid(1000 + n); `fields` replace its keys."""
    rec = {"v": 1, "id": aid(n), "repo_root": XDIR + "/repo%d" % n, "task": "general", "session_id": uid(1000 + n),
           "name": "repo%d: general" % n, "origin": "opened", "cwd": XDIR + "/repo%d" % n, "worktree": None,
           "root": {"session_id": uid(1), "repo_root": XDIR + "/main"},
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
            if DRIVE:
                _on_a_drive(sessions)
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
        if os.name == "nt":
            runner = mock.patch.object(terminal, "subprocess", _through_python(self.luneterm))
            runner.start()
            self.addCleanup(runner.stop)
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

    def check_args(self, action, flag, value, repo, caller=None, override=False):
        """["--check", id] of a clash check asked through the CLI. The scene must leave nobody affected (clear), or
        `override` takes the check past its clash the way the user's own press does."""
        import json
        caller = caller or uid(9000)
        out, _ = self.ok("project-agents", "check", "ask", repo, "--for", action, flag, value, "--caller", caller,
                         "--json")
        got = json.loads(out)
        if override:
            self.ok("project-agents", "check", "override", got["id"], "--caller", caller)
        else:
            self.assertEqual(got["state"], "clear", out)
        return ["--check", got["id"]]

    def need_fake(self):
        """Skip a test that runs the fake `luneterm` where there is none to run."""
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
