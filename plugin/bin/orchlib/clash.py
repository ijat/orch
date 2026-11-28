"""Clash facts (roadmap contract C5): who could be hurt by one action in one repo, from what is on this machine now.

    facts(repo, action, target, asker) -> {"v": 1, "repo", "action", "target", "affected": [...], "unknown": [...]}

`action` is merge, push, forget, stop or adopt; `target` is exactly {"branch": B} (merge, push), {"agent": ID} (forget,
stop) or {"session": UUID} (adopt) (D2). Read-only: it writes nothing and takes no lock, so a hook can import it. The
facts are a snapshot (R12): a session can start editing a moment later, and git's own refusals stay the last line.

An `affected` entry is {"kind": "session"|"task"|"repo", "id", "name", "why", "ask"}: `id` a session id, `<repo
folder>/<slug>` or a checkout path; `name` cleaned, "" when none; `ask` the session id orch would ask, or None. A "repo"
entry is a blocker (the repo's own state blocks the action). An `unknown` entry is {"kind": "sessions"|"git"|"session"|
"task", "id", "why"}: something orch could not read, which the check treats as a clash.

Who is affected (D3): a session whose cwd is in the checkout the action changes or removes, or in a worktree whose own
changes share a file with a merge; an orch task whose worktree is such a checkout. The same repo alone is never enough.
Everything read from outside (session files, git output, status.md) is data: cleaned before it is shown, never run,
never written to, compared only after realpath, and git's paths are always read NUL-separated (-z).
"""
import collections
import os
import time

from . import current, infer, merge, pa_store, pa_worktree, paths, sessionfacts
from . import status as st
from .paths import OrchError, expanduser

ACTIONS = ("merge", "push", "forget", "stop", "adopt")
TARGET_KEY = {"merge": "branch", "push": "branch", "forget": "agent", "stop": "agent", "adopt": "session"}
GIT_TIMEOUT = 5          # seconds for one git call when no deadline is given
DEADLINE_MARGIN = 0.2    # a git call is not started with less than this left of the deadline
FILES_SHOWN = 5
FILE_LIMIT = 80
NAME_LIMIT = 80
WHY_LIMIT = 300
KIND_ORDER = {"session": 0, "task": 1, "repo": 2}

Checkout = collections.namedtuple("Checkout", "path norm ref main")    # ref: the full branch ref, None when detached
Task = collections.namedtuple("Task", "label worktree driver")         # worktree: real path or None


class _Stop(Exception):
    """The deadline is reached: stop gathering, report what there is."""


def _norm(path):
    return os.path.normcase(os.path.realpath(path))


def _same(a, b):
    return _norm(a) == _norm(b) or current.same_dir(a, b)


def _clean(text, limit=WHY_LIMIT):
    return pa_store.clean_text(text, limit)


def parse_target(action, branch=None, agent=None, session=None):
    """The `target` dict for `action` from the three option values: exactly the one that action takes, else exit 2."""
    if action not in TARGET_KEY:
        raise OrchError("unknown action %.40r; one of %s" % (action, ", ".join(ACTIONS)), 2)
    given = {k: v for k, v in (("branch", branch), ("agent", agent), ("session", session)) if v is not None}
    key = TARGET_KEY[action]
    if list(given) != [key]:
        raise OrchError("%s takes exactly --%s" % (action, key), 2)
    return {key: given[key]}


class _Gather(object):
    def __init__(self, repo, action, target, asker, deadline):
        self.repo, self.action, self.target = repo, action, target
        self.asker = asker if pa_store.is_uuid(asker) else None
        self.deadline = deadline
        self.affected = {}    # (kind, id) -> entry
        self.unknown = []
        self.checkouts = []
        self.live = ()         # the live sessions, the asker's own left out
        self.everyone = ()     # the live sessions, all
        self.tasks = []

    # -- recording ----------------------------------------------------------------------------------------------

    def add(self, kind, ident, name, why, ask):
        """One affected party; the same one reached for a second reason gets the reasons joined."""
        why = _clean(why)
        entry = self.affected.get((kind, ident))
        if entry is None:
            self.affected[(kind, ident)] = {"kind": kind, "id": ident, "name": _clean(name, NAME_LIMIT), "why": why,
                                            "ask": ask}
        elif why not in entry["why"].split("; "):
            entry["why"] = _clean(entry["why"] + "; " + why)

    def unk(self, kind, ident, why):
        self.unknown.append({"kind": kind, "id": _clean(ident, 120), "why": _clean(why, 200)})

    def git(self, path, *args, ok=(0,)):
        """merge.git with this run's time limit; the Res when its exit code is in `ok`, else None after recording the
        failure as unknown. Raises _Stop when the deadline leaves no time to start a command."""
        if self.deadline is None:
            timeout = GIT_TIMEOUT
        else:
            timeout = self.deadline - time.monotonic()
            if timeout <= DEADLINE_MARGIN:
                raise _Stop()
        res = merge.git(path, *args, timeout=timeout)
        if res.rc in ok:
            return res
        self.unk("git", "git %s in %s" % (args[0], _clean(path, 60)), "exit %d: %s" % (res.rc, merge.first_lines(res, 1)))
        return None

    # -- what is on this machine --------------------------------------------------------------------------------

    def load_checkouts(self):
        main = Checkout(self.repo, _norm(self.repo), None, True)
        self.checkouts = [main]
        res = self.git(self.repo, "worktree", "list", "--porcelain", "-z")
        if res is None:
            return
        found = []
        for entry in pa_worktree._entries(res.out):
            path = entry["worktree"]
            if not os.path.isabs(path):
                continue
            found.append(Checkout(os.path.realpath(path), _norm(path), entry.get("branch"), _same(path, self.repo)))
        if any(c.main for c in found):
            self.checkouts = found

    def load_sessions(self):
        if self.deadline is None:
            facts = sessionfacts.read()
        else:    # the one `ps` run gets what is left of the time, as a git call does
            left = self.deadline - time.monotonic()
            if left <= DEADLINE_MARGIN:
                raise _Stop()
            facts = sessionfacts.read(timeout=left)
        if facts.state != sessionfacts.OK:
            self.unk("sessions", "", "cannot read Claude Code's session files")
            return
        self.everyone = facts.live
        self.live = tuple(e for e in facts.live if e.session_id != self.asker)

    def load_tasks(self):
        try:
            found = infer.candidates(paths.orch_root())
        except OSError:
            self.unk("task", "", "cannot read the orch tasks")
            return
        for task_dir, worktree, driver in found:
            try:
                text = st.read_text_like_index(os.path.join(task_dir, "status.md"))
            except OSError:
                continue
            where = expanduser(current.field(text, "repo"))
            if not os.path.isabs(where) or not _same(where, self.repo):
                continue
            wt = expanduser(worktree)
            self.tasks.append(Task(infer.label(task_dir), os.path.realpath(wt) if os.path.isabs(wt) else None,
                                   driver if pa_store.is_uuid(driver) else None))

    def checkout_of(self, cwd):
        """The checkout `cwd` is in: the deepest one that is `cwd` or above it (a nested worktree wins over the main
        checkout that holds it; /a/repo2 is not in /a/repo), or None."""
        here = os.path.realpath(cwd)
        while True:
            for co in self.checkouts:
                if os.path.normcase(here) == co.norm or current.same_dir(here, co.path):
                    return co
            parent = os.path.dirname(here)
            if parent == here:
                return None
            here = parent

    def checkout_at(self, path):
        for co in self.checkouts:
            if _same(path, co.path):
                return co
        return None

    def sessions_in(self, co):
        """The live sessions (the asker left out) whose cwd is in checkout `co`."""
        return [e for e in self.live if self.checkout_of(e.cwd) is co]

    def tasks_in(self, co, branch_ref=None):
        """The tasks (the asker's own left out) whose worktree is `co`, or, with `branch_ref`, whose checked out branch
        it is."""
        out = []
        for task in self.tasks:
            if task.driver is not None and task.driver == self.asker:
                continue
            mine = task.worktree is not None and self.checkout_at(task.worktree)
            if (co is not None and mine is co) or (branch_ref is not None and mine and mine.ref == branch_ref):
                out.append(task)
        return out

    def add_sessions(self, co, why):
        for entry in self.sessions_in(co):
            self.add("session", entry.session_id, entry.name, why, entry.session_id)

    def add_tasks(self, tasks, why):
        live = {e.session_id for e in self.everyone}
        for task in tasks:
            ask = task.driver if task.driver in live else None    # no live session: listed, not asked (D4)
            self.add("task", task.label, "", why, ask)

    # -- git facts ------------------------------------------------------------------------------------------------

    def branch_ref(self, branch):
        """refs/heads/<branch>, which must name a commit; exit 2 for a name git would not take or a missing branch."""
        if (not isinstance(branch, str) or not branch or merge.UNSAFE_REF_RE.search(branch) or "\0" in branch
                or branch.endswith((".lock", "/", ".")) or ".." in branch):
            raise OrchError("not a branch name: %.80r" % (branch,), 2)
        ref = "refs/heads/" + branch
        res = self.git(self.repo, "rev-parse", "--verify", "--quiet", ref + "^{commit}", ok=(0, 1))
        if res is not None and res.rc == 1:
            raise OrchError("no branch %s in %s" % (_clean(branch, 80), self.repo), 2)
        return ref

    def in_progress(self, path):
        """The merge, rebase or pick state files in `path`'s git dir; None when git could not tell."""
        res = self.git(path, "rev-parse", "--absolute-git-dir")
        if res is None:
            return None
        return [n for n in merge.IN_PROGRESS if os.path.exists(os.path.join(res.text, n))]

    def changed(self, path, untracked):
        """The paths `git status` lists in `path` (renames both ways), None when git could not tell."""
        args = ["status", "--porcelain", "-z"] + ([] if untracked else ["--untracked-files=no"])
        res = self.git(path, *args)
        if res is None:
            return None
        fields, out, i = res.out.split("\0"), [], 0
        while i < len(fields):
            field = fields[i]
            i += 1
            if len(field) < 4:
                continue
            out.append(field[3:])
            if ("R" in field[:2] or "C" in field[:2]) and i < len(fields):    # `XY new\0old\0`
                out.append(fields[i])
                i += 1
        return out

    def diff_names(self, path, rng):
        """{normalised name: name} of `git diff --name-only -z <rng>` in `path`, None when git could not tell."""
        res = self.git(path, "diff", "--name-only", "-z", rng)
        return None if res is None else {os.path.normcase(n): n for n in res.out.split("\0") if n}

    # -- the five actions -----------------------------------------------------------------------------------------

    def do_merge(self, branch):
        ref = self.branch_ref(branch)
        head = self.git(self.repo, "rev-parse", "--verify", "HEAD")
        sym = self.git(self.repo, "symbolic-ref", "-q", "HEAD", ok=(0, 1))
        if sym is not None and sym.rc == 1:
            self.add("repo", self.repo, "", "the main checkout is on no branch (detached HEAD)", None)
        dirty = self.changed(self.repo, False)
        if dirty:
            self.add("repo", self.repo, "", "%d changed tracked path(s) in the main checkout" % len(dirty), None)
        busy = self.in_progress(self.repo)
        if busy:
            self.add("repo", self.repo, "", "a %s is in progress in the main checkout" % ", ".join(busy), None)
        main = self.checkout_at(self.repo)
        self.add_sessions(main, "works in the main checkout, which the merge changes of %s" % _clean(branch, 80))
        self.add_tasks(self.tasks_in(main), "its worktree is the main checkout, which the merge changes")
        if head is None:
            return
        merged = self.diff_names(self.repo, "%s...%s" % (head.text, ref))
        if not merged:
            return
        for co in self.checkouts:
            if co.main or co.ref == ref:
                continue
            sessions, tasks = self.sessions_in(co), self.tasks_in(co)
            if not sessions and not tasks:
                continue
            files = self.worktree_files(co, head.text)
            if files is None:
                continue
            shared = sorted(set(files) & set(merged))
            if not shared:
                continue
            shown = ", ".join(_clean(files[n], FILE_LIMIT) for n in shared[:FILES_SHOWN])
            more = " and %d more" % (len(shared) - FILES_SHOWN) if len(shared) > FILES_SHOWN else ""
            why = "works in %s, whose changes share %s%s with the merge" % (_clean(co.path, 100), shown, more)
            for entry in sessions:
                self.add("session", entry.session_id, entry.name, why, entry.session_id)
            self.add_tasks(tasks, "its worktree %s shares %s%s with the merge" % (_clean(co.path, 100), shown, more))

    def worktree_files(self, co, base):
        """{normalised name: name} of what the worktree changed against `base` and what is uncommitted or untracked
        there, None when git could not tell."""
        committed = self.diff_names(co.path, "%s...HEAD" % base)
        uncommitted = self.changed(co.path, True)
        if committed is None or uncommitted is None:
            return None
        files = dict(committed)
        for name in uncommitted:
            files[os.path.normcase(name)] = name
        return files

    def do_push(self, branch):
        ref = self.branch_ref(branch)
        here = next((c for c in self.checkouts if c.ref == ref), None)
        if here is not None:
            self.add_sessions(here, "works in the checkout where %s is checked out" % _clean(branch, 80))
            busy = self.in_progress(here.path)
            if busy:
                self.add("repo", here.path, "", "a %s is in progress in the checkout of %s"
                         % (", ".join(busy), _clean(branch, 80)), None)
        self.add_tasks(self.tasks_in(here, ref), "its worktree is, or is on, %s" % _clean(branch, 80))

    def agent_record(self, agent):
        rec = pa_store.load_record(agent) if pa_store.is_agent_id(agent) else None
        if rec is None:
            raise OrchError("no readable record for %.80s" % (agent,), 2)
        if not isinstance(rec.get("repo_root"), str) or not _same(rec["repo_root"], self.repo):
            raise OrchError("project agent %s is not in %s" % (agent, self.repo), 2)
        return rec

    def do_forget(self, agent):
        rec = self.agent_record(agent)
        got = pa_worktree._stored(rec)
        if got is None:
            return
        path = got[1]
        co = self.checkout_at(path)
        if co is None:
            co = Checkout(os.path.realpath(path), _norm(path), None, False)
            self.checkouts.append(co)
        self.add_sessions(co, "works in %s, which forget removes" % _clean(path, 100))
        self.add_tasks(self.tasks_in(co), "its worktree is %s, which forget removes" % _clean(path, 100))
        if os.path.lexists(path):
            files = self.changed(path, True)
            if files:
                self.add("repo", path, "", "%d uncommitted or untracked path(s) in %s" % (len(files), _clean(path, 100)),
                         None)

    def do_stop(self, agent):
        rec = self.agent_record(agent)
        records = pa_store.load_records()[0]
        hit = []
        if pa_store.busy(rec):
            hit.append((rec, "is working and would be stopped"))
        for below in pa_store.descendants(records, rec):
            if pa_store.busy(below):
                hit.append((below, "was opened through %s and would be stopped with it" % _clean(_label(rec), 80)))
        live = {e.session_id: e for e in self.live}
        for one, why in hit:
            entry = live.get(one["session_id"])
            if entry is not None:
                self.add("session", entry.session_id, entry.name or _label(one),
                         "project agent %s %s" % (_clean(_label(one), 80), why), entry.session_id)

    def do_adopt(self, session):
        if not pa_store.is_uuid(session):
            raise OrchError("not a session id (a UUID): %.80r" % (session,), 2)
        found = [e for e in self.everyone if e.session_id == session]
        if not found:
            if not self.unknown:    # a registry that cannot be read already says so
                self.unk("session", session, "no live session has this id")
            return
        cwds = {e.cwd for e in found}
        if len(cwds) > 1:
            self.unk("session", session, "live processes in different folders share this session id")
            return
        if self.checkout_of(found[0].cwd) is None:
            raise OrchError("session %s is not in %s" % (session, self.repo), 2)
        if session != self.asker:
            self.add("session", session, found[0].name, "would be managed by orch from now on", session)

    # -- the whole -------------------------------------------------------------------------------------------------

    def run(self):
        try:
            self.load_checkouts()
            self.load_sessions()
            self.load_tasks()
            value = next(iter(self.target.values()))
            {"merge": self.do_merge, "push": self.do_push, "forget": self.do_forget, "stop": self.do_stop,
             "adopt": self.do_adopt}[self.action](value)
        except _Stop:
            self.unk("git", "", "time limit")
        entries = sorted(self.affected.values(), key=lambda e: (KIND_ORDER[e["kind"]], e["id"]))
        return {"v": 1, "repo": self.repo, "action": self.action, "target": self.target, "affected": entries,
                "unknown": self.unknown}


def _label(rec):
    name = rec.get("name")
    return name if isinstance(name, str) and name else rec["id"]


def facts(repo, action, target, asker, deadline=None):
    """The clash facts for `action` on `target` in the main checkout `repo` (see the module text). `asker` is the asking
    session's id or None; it and its own task are left out. `deadline` is an absolute time.monotonic() value: no git
    command starts with less than DEADLINE_MARGIN left, each runs with the time that is left as its timeout, and what
    is gathered so far is returned with an `unknown` entry "time limit". Exit 2 (OrchError) for a target that does not
    fit the action or does not exist."""
    if action not in TARGET_KEY:
        raise OrchError("unknown action %.40r" % (action,), 2)
    if not isinstance(target, dict) or list(target) != [TARGET_KEY[action]]:
        raise OrchError("%s takes exactly --%s" % (action, TARGET_KEY[action]), 2)
    return _Gather(repo, action, target, asker, deadline).run()


# -- the push dialog's line (D8) -------------------------------------------------------------------------------------

HOOK_LINE_LIMIT = 500


def _locate(g, cwd):
    """(main checkout, branch checked out at `cwd`, None), or (None, None, why) when `cwd` is in no ordinary checkout
    with a branch or git cannot tell. Raises _Stop at the deadline."""
    res = g.git(cwd, "rev-parse", "--git-common-dir")
    if res is None:
        return None, None, "; ".join(u["why"] for u in g.unknown) or "git could not tell"
    common = os.path.realpath(os.path.join(cwd, res.text))
    if os.path.basename(common) != ".git":
        return None, None, "not an ordinary git checkout"
    res = g.git(cwd, "symbolic-ref", "-q", "HEAD", ok=(0, 1))
    if res is None:
        return None, None, "; ".join(u["why"] for u in g.unknown) or "git could not tell"
    if res.rc == 1 or not res.text.startswith("refs/heads/"):
        return None, None, "no branch is checked out here"
    return os.path.dirname(common), res.text[len("refs/heads/"):], None


def _describe(got, branch):
    sessions = [e["name"] or e["id"][:8] for e in got["affected"] if e["kind"] == "session"]
    tasks = [e["id"] for e in got["affected"] if e["kind"] == "task"]
    blockers = [e["why"] for e in got["affected"] if e["kind"] == "repo"]
    parts = []
    if sessions:
        parts.append("other live session(s) there: %s" % ", ".join(sessions))
    if tasks:
        parts.append("orch task(s): %s" % ", ".join(tasks))
    if blockers:
        parts.append("blocked: %s" % "; ".join(blockers))
    return "; ".join(parts) or "no other live session or orch task found for %s" % branch


def hook_line(cwd, asker, deadline):
    """What the push dialog adds while project agents are on: " Clash facts: <line>" for the branch checked out at
    `cwd`, or " Clash facts unknown: <why>" when `deadline` (a time.monotonic() value) is reached, git or the facts
    fail, or no branch is checked out. At most HOOK_LINE_LIMIT characters, cleaned. Never raises."""
    try:
        g = _Gather(cwd, "push", {"branch": ""}, asker, deadline)
        try:
            main, branch, why = _locate(g, cwd)
        except _Stop:
            main, branch, why = None, None, "time limit"
        if main is None:
            text = " Clash facts unknown: %s" % why
        else:
            got = facts(main, "push", {"branch": branch}, asker, deadline=deadline)
            line = _describe(got, _clean(branch, 80))
            if got["unknown"]:
                text = " Clash facts unknown: %s" % "; ".join(u["why"] for u in got["unknown"])
                if got["affected"]:
                    text += ". Known so far: %s" % line
            else:
                text = " Clash facts: %s" % line
    except OrchError as exc:
        text = " Clash facts unknown: %s" % exc
    except BaseException as exc:    # the dialog does not depend on the facts
        text = " Clash facts unknown: %s" % type(exc).__name__
    return pa_store.clean_text(text, HOOK_LINE_LIMIT)
