"""A project agent's worktree: `<repo>/.claude/worktrees/pa-<key>` on the branch `pa/<key>`, made from the main checkout's
current branch, and taken away again only by git's own non-forcing rules.

orch never edits, resets or removes a checkout or branch it did not create: every git call here names only `pa/<key>` or
`.claude/worktrees/pa-<key>` (and reads HEAD, the branch's upstream, the worktree list and which refs hold a commit).
Never `prune`, never `--force`, never `-D`. A worktree is made, opened and removed only inside the repo's own
`.claude/worktrees`, with no link or junction on the way (place_problem), and forget never leaves a commit on no ref.
The runners (_git, _docs_link) are module-level so tests can replace them.
"""
import os
import subprocess
import sys

from . import merge, settings
from .pa_store import is_key
from .paths import OrchError, is_link, remove_link, warn_stderr

ADD_TIMEOUT = 120
TIMEOUT = 30
BIN = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))   # plugin/bin
NOT_MERGED = "error: the branch '%s' is not fully merged"


class NothingMade(OrchError):
    """create() refused before `git worktree add` ran: no path or branch is this call's to take back."""


def _git(repo, *args, **kw):
    """One git call as an argv list (merge.git: no shell, the repo-location variables dropped, forbidden arguments
    refused); returns merge.Res."""
    return merge.git(repo, *args, timeout=kw.get("timeout", TIMEOUT))


def _docs_link(worktree):
    """`orch docs link -C <worktree>` through this plugin's own orch; (ok, reason)."""
    argv = [sys.executable, os.path.join(BIN, "orch"), "docs", "link", "-C", worktree]
    try:
        res = subprocess.run(argv, stdin=subprocess.DEVNULL, stdout=subprocess.PIPE, stderr=subprocess.PIPE,
                             timeout=TIMEOUT)
    except subprocess.TimeoutExpired:
        return False, "timed out after %ds" % TIMEOUT
    except OSError as exc:
        return False, str(exc)
    if res.returncode != 0:
        text = (res.stderr or res.stdout).decode("utf-8", "replace").strip()
        return False, " / ".join(text.splitlines()[:2]) or "exit %d" % res.returncode
    return True, ""


def names(repo, key):
    """(path, branch) for `key` in the main checkout `repo`; OrchError 2 for a key that is not a valid task key."""
    if not is_key(key):
        raise OrchError("not a task key: %.80r" % (key,), 2)
    return os.path.join(repo, ".claude", "worktrees", "pa-" + key), "pa/" + key


def _place_problem(repo, path):
    """Why `path` (`<repo>/.claude/worktrees/pa-<key>`) is no place to make, open or remove a worktree in, else None.

    A repo can carry `.claude` or `.claude/worktrees` as a committed link, and git follows a link on the way: the
    checkout would land wherever it points (S1). So `.claude`, `.claude/worktrees` and the path itself must not be a
    link or junction, the first two must be folders where they exist, and the folder holding the path must really be
    `<real repo>/.claude/worktrees`. No git call; nothing is made."""
    holder = os.path.dirname(path)
    for p in (os.path.dirname(holder), holder, path):
        if is_link(p):
            return "%s is a link or junction; an agent's worktree goes only in the repo's own .claude/worktrees" % p
    for p in (os.path.dirname(holder), holder):
        if os.path.lexists(p) and not os.path.isdir(p):
            return "%s is not a folder" % p
    if os.path.lexists(holder):
        real, want = os.path.realpath(holder), os.path.join(os.path.realpath(repo), ".claude", "worktrees")
        if os.path.normcase(real) != os.path.normcase(want):
            return "%s is really %s, not %s" % (holder, real, want)
    return None


def place_problem(rec):
    """For a reopen: why the record's folder is not its own worktree in a safe place (_place_problem), else None. A
    record with no worktree (an adopted session) has nothing to check."""
    try:
        got = _stored(rec)
    except OrchError as exc:
        return str(exc)
    if got is None:
        return None
    repo, path, _branch = got
    if rec.get("cwd") != path:
        return "record %s's folder %.300r is not its worktree %s" % (rec.get("id"), rec.get("cwd"), path)
    return _place_problem(repo, path)


def _owner(records, repo, path, branch):
    """The id of the record whose worktree is this path or this repo's branch, else None."""
    for rec in records or ():
        wt = rec.get("worktree") if isinstance(rec, dict) else None
        if not isinstance(wt, dict):
            continue
        if wt.get("path") == path or (wt.get("branch") == branch and rec.get("repo_root") == repo):
            return rec.get("id")
    return None


def plan(repo, key, records=()):
    """{"path","branch","base","owner"} for a new worktree of `key` in the main checkout `repo`.

    OrchError 2 when the place is not safe (_place_problem: checked before any git call), when the main checkout is
    detached, or when the path (any kind) or `refs/heads/pa/<key>` exists and no record in `records` owns them. `owner`
    is the owning record's id when one does, else None."""
    path, branch = names(repo, key)
    problem = _place_problem(repo, path)
    if problem is not None:
        raise OrchError("%s; nothing made" % problem, 2)
    head = _git(repo, "symbolic-ref", "--short", "-q", "HEAD")
    if not head.ok or not head.text:
        raise OrchError("the main checkout has no branch checked out (%s)" % repo, 2)
    ref = _git(repo, "show-ref", "--verify", "--quiet", "refs/heads/" + branch)
    if ref.rc not in (0, 1):
        raise OrchError("cannot check branch %s in %s: %s" % (branch, repo, merge.first_lines(ref, 2)), 2)
    found = [what for what, there in ((path, os.path.lexists(path)), ("branch " + branch, ref.rc == 0)) if there]
    owner = _owner(records, repo, path, branch) if found else None
    if found and owner is None:
        raise OrchError("%s already exist%s and no project agent owns it; nothing made or reused"
                        % (" and ".join(found), "s" if len(found) == 1 else ""), 2)
    return {"path": path, "branch": branch, "base": head.text, "owner": owner}


def create(repo, key, records=()):
    """Make the worktree and its branch from the main checkout's current branch; returns {"path","branch","base"}.

    With `agent_docs` on, `orch docs link -C <worktree>` follows (a failure is one warning, not fatal). A refusal before
    `git worktree add` runs is NothingMade; a failed `git worktree add` is a plain OrchError (it may have left the
    branch)."""
    try:
        p = plan(repo, key, records)
    except OrchError as exc:
        raise NothingMade(str(exc), exc.code)
    if p["owner"] is not None:
        raise NothingMade("%s or %s already belongs to project agent %s; nothing made"
                          % (p["path"], p["branch"], p["owner"]), 2)
    rel = "/".join((".claude", "worktrees", "pa-" + key))
    res = _git(repo, "worktree", "add", rel, "-b", p["branch"], p["base"], timeout=ADD_TIMEOUT)
    if not res.ok:
        raise OrchError("git worktree add failed in %s: %s" % (repo, merge.first_lines(res, 3)), 2)
    if settings.get("agent_docs") == "on":
        ok, why = _docs_link(p["path"])
        if not ok:
            warn_stderr("orch docs link -C %s failed: %s" % (p["path"], why))
    return {"path": p["path"], "branch": p["branch"], "base": p["base"]}


def _stored(rec):
    """(repo, path, branch) of a record with a worktree, None for one without (an adopted agent); OrchError 2 when the
    stored path or branch is not the one recomputed from repo_root and task."""
    wt = rec.get("worktree")
    if wt is None:
        return None
    repo = rec.get("repo_root")
    if not isinstance(repo, str) or not os.path.isabs(repo) or not isinstance(wt, dict):
        raise OrchError("record %s has no usable repo_root or worktree" % rec.get("id"), 2)
    path, branch = names(repo, rec.get("task"))
    if wt.get("path") != path or wt.get("branch") != branch:
        raise OrchError("record %s names worktree %.300r on %.80r, not %s on %s"
                        % (rec.get("id"), wt.get("path"), wt.get("branch"), path, branch), 2)
    return repo, path, branch


def _entries(out):
    """`git worktree list --porcelain -z` as [{"worktree": path, "HEAD": sha, "branch": ref, "detached": "", …}]."""
    entries, cur = [], None
    for field in out.split("\0"):
        if field.startswith("worktree "):
            cur = {"worktree": field[len("worktree "):]}
            entries.append(cur)
        elif cur is not None and field:
            name, _, value = field.partition(" ")
            cur[name] = value
    return entries


def _same_place(listed, path):
    """Whether git's listed worktree path and `path` name one folder: the same real path (case-folded where the OS folds
    case), or one folder on disk (a case-insensitive disk keeps the case it was given)."""
    if os.path.normcase(os.path.realpath(listed)) == os.path.normcase(os.path.realpath(path)):
        return True
    try:
        return os.path.samefile(listed, path)
    except (OSError, ValueError):
        return False


def _refs_holding(repo, commit):
    """Up to two refs whose history holds `commit` (a sha or a full ref name), None when git cannot tell."""
    res = _git(repo, "for-each-ref", "--contains", commit, "--count=2", "--format=%(refname)")
    if not res.ok:
        return None
    return [line for line in res.out.split("\n") if line]


def _head_problem(repo, path):
    """Why removing the worktree at `path` would lose a commit or cannot be judged, else None (F16).

    `git worktree remove` drops a clean worktree whatever its HEAD is, so a HEAD detached at a commit that no branch,
    tag or other ref holds would be left on no ref. Read from the main checkout: git's worktree list and the refs that
    hold the commit; no git runs inside the worktree."""
    res = _git(repo, "worktree", "list", "--porcelain", "-z")
    if not res.ok:
        return "cannot read git's worktree list in %s: %s" % (repo, merge.first_lines(res, 2))
    mine = [e for e in _entries(res.out) if _same_place(e["worktree"], path)]
    if not mine:
        return "git lists no worktree at %s" % path if os.path.lexists(path) else None
    if "detached" not in mine[0]:
        return None
    sha = mine[0].get("HEAD", "")
    if not merge.HEX_RE.match(sha):
        return "cannot read which commit the worktree %s is on" % path
    held = _refs_holding(repo, sha)
    if held is None:
        return "cannot tell which refs hold commit %s in %s" % (sha, repo)
    if not held:
        return ("the worktree %s is on no branch (HEAD detached at %s) and no branch, tag or other ref holds that "
                "commit, so removing the worktree would lose it; keep it first (git -C %s branch <name> %s)"
                % (path, sha[:12], repo, sha))
    return None


def check_forget(rec):
    """None when forget may remove this record's worktree and branch, else the reason (git's, for an unmerged branch).

    Before any git call: the path and branch must be the recomputed ones, in a safe place (_place_problem). Then forget
    must leave no commit on no ref: a worktree git lists there with a detached HEAD needs a ref that holds that commit
    (_head_problem), and the branch must be merged by `git branch -d`'s rule (into its upstream when one is set and
    resolves, else into the main checkout's HEAD) and its tip held by some other ref too, which a detached main
    checkout's HEAD is not."""
    try:
        got = _stored(rec)
    except OrchError as exc:
        return "%s; nothing removed" % exc
    if got is None:
        return None
    repo, path, branch = got
    problem = _place_problem(repo, path) or _head_problem(repo, path)
    if problem is not None:
        return "%s; nothing removed" % problem
    ref = "refs/heads/" + branch
    there = _branch_there(repo, branch)
    if there is None:
        return "cannot check branch %s in %s" % (branch, repo)
    if not there:
        return None                     # already gone (merged and deleted by hand, or an undone open): nothing to check
    target = "HEAD"
    up = _git(repo, "for-each-ref", "--format=%(upstream)", ref)
    if up.ok and up.text and _git(repo, "rev-parse", "--verify", "-q", up.text + "^{commit}").ok:
        target = up.text
    merged = _git(repo, "merge-base", "--is-ancestor", ref, target)
    if merged.rc == 1:
        return NOT_MERGED % branch
    if not merged.ok:
        return merge.first_lines(merged, 2)
    held = _refs_holding(repo, ref)
    if held is None:
        return "cannot tell which refs hold %s in %s; nothing removed" % (branch, repo)
    if not [r for r in held if r != ref]:
        return ("no branch, tag or other ref but %s holds its tip (it is merged only into the main checkout's "
                "detached HEAD), so deleting it would leave that commit on no ref; check out a branch in %s first; "
                "nothing removed" % (branch, repo))
    return None


def _branch_there(repo, branch):
    """True when `refs/heads/<branch>` exists, False when it does not, None when git cannot tell."""
    ref = _git(repo, "show-ref", "--verify", "--quiet", "refs/heads/" + branch)
    return {0: True, 1: False}.get(ref.rc)


def _sweep_links(folder):
    """Take away the directory links under `folder`, never what they point at, and the folders that leaves empty. A
    file stays, and so does every folder above it."""
    if is_link(folder):
        return
    try:
        for name in os.listdir(folder):
            path = os.path.join(folder, name)
            if is_link(path):
                remove_link(path)
            elif os.path.isdir(path):
                _sweep_links(path)
        os.rmdir(folder)
    except OSError:
        pass


def remove(rec):
    """`git worktree remove <path>` (skipped when the path is gone), then `git branch -d pa/<key>` (skipped when the
    branch is gone). None when both went
    through, else the refusal verbatim (the branch is not touched after a refused worktree removal).

    Git for Windows reports a removal as done and leaves a junction (the docs link `.agent`) and the folder holding it;
    those go too, or the key could not be opened again. Nothing is removed through a link or junction on the way
    (_place_problem, before any git call)."""
    try:
        got = _stored(rec)
    except OrchError as exc:
        return "%s; nothing removed" % exc
    if got is None:
        return None
    repo, path, branch = got
    problem = _place_problem(repo, path)
    if problem is not None:
        return "%s; nothing removed" % problem
    if os.path.lexists(path):
        res = _git(repo, "worktree", "remove", path)
        if not res.ok:
            return merge.first_lines(res, 3)
        if os.path.lexists(path):
            _sweep_links(path)
            if os.path.lexists(path):
                warn_stderr("%s is no longer a worktree but could not be removed" % path)
    there = _branch_there(repo, branch)
    if there is None:
        return "cannot check branch %s in %s" % (branch, repo)
    if not there:
        return None                     # a missing branch is nothing to remove, as a missing path is
    res = _git(repo, "branch", "-d", branch)
    if not res.ok:
        return merge.first_lines(res, 3)
    return None
