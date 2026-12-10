"""Is an earlier implementer pass still writing in the worktree? Read by `orch spawn` before it journals a new pass.

A finish notice can arrive while the agent it names is still working (a spurious `finished`), and the orchestrator then
sends a second implementer into the same worktree. Three probes, each "live" within LIVE_SEC: the earlier agent's
transcript, a process whose cwd is inside the worktree, an uncommitted file changed in the worktree. Any one fires.
Never raises; a probe that cannot run adds nothing and says so on stderr."""
import os
import subprocess
import threading

from . import flow
from .paths import task_names, warn_stderr

LIVE_SEC = 300          # a signal older than this is not live
LSOF_TIMEOUT = 4        # s
GIT_TIMEOUT = 5         # s; runs beside the process probe, so the two together take ~5 s at the very worst
MAX_PROC = 3


def _last_pass(journal, role):
    """-> (spawn record, index) of the role's latest `spawn` when no later `return` of the role says `done`, else (None, None)."""
    i_s = None
    ret = None
    for i, rec in enumerate(journal):
        if rec.get("role") != role:
            continue
        k = flow.kind_of(rec)
        if k == "spawn":
            i_s, ret = i, None
        elif k == "return":
            ret = rec
    if i_s is None or (ret is not None and ret.get("outcome") == "done"):
        return None, None
    return journal[i_s], i_s


def _part_worktree(task_wt, slug, part):
    """The worktree on refs/heads/orch/<slug>--<part> (`git worktree list --porcelain` run in the task worktree), or None."""
    if not task_wt:
        return None
    want = "refs/heads/orch/%s--%s" % (slug, part)
    r = subprocess.run(["git", "-C", task_wt, "worktree", "list", "--porcelain"], stdout=subprocess.PIPE,
                       stderr=subprocess.DEVNULL, encoding="utf-8", errors="replace", timeout=GIT_TIMEOUT)
    if r.returncode != 0:
        return None
    path = None
    for line in r.stdout.splitlines():
        if line.startswith("worktree "):
            path = line[len("worktree "):]
        elif line.strip() == "branch " + want and path and os.path.isdir(path):
            return path
    return None


def _inside(path, root):
    return path == root or path.startswith(root.rstrip(os.sep) + os.sep)


def _stat_ppid(pid):
    """Parent pid from /proc/<pid>/stat (the command field may hold spaces and parentheses: cut at the last `)`)."""
    with open("/proc/%s/stat" % pid, encoding="utf-8", errors="replace") as fh:
        return int(fh.read().rpartition(")")[2].split()[1])


def _cwds():
    """[(pid, ppid, command, cwd)] of every process whose cwd can be read, all from one snapshot. Raises
    OSError/SubprocessError when it cannot run."""
    out = []
    if os.path.isdir("/proc/self"):
        for name in os.listdir("/proc"):
            if not name.isdigit():
                continue
            try:
                cwd = os.readlink("/proc/%s/cwd" % name)
                with open("/proc/%s/comm" % name, encoding="utf-8", errors="replace") as fh:
                    comm = fh.read().strip()
                out.append((int(name), _stat_ppid(name), comm, cwd))
            except (OSError, ValueError, IndexError):
                continue
        return out
    r = subprocess.run(["lsof", "-a", "-d", "cwd", "-FpRcn"], stdout=subprocess.PIPE, stderr=subprocess.DEVNULL,
                       encoding="utf-8", errors="replace", timeout=LSOF_TIMEOUT, cwd=os.sep)
    pid = ppid = comm = None
    for line in r.stdout.splitlines():
        tag, val = line[:1], line[1:]
        if tag == "p" and val.isdigit():
            pid, ppid, comm = int(val), 0, ""
        elif tag == "R" and val.isdigit():
            ppid = int(val)
        elif tag == "c":
            comm = val
        elif tag == "n" and pid is not None:
            out.append((pid, ppid, comm, val))
    if not out and r.returncode not in (0, 1):
        raise OSError("lsof exit %d" % r.returncode)
    return out


def _orch_own(rows):
    """Predicate on a pid: this process, an ancestor of it, or a descendant of it (a `git status` it started for the file
    probe, whose cwd is the worktree), by the parent links of the one snapshot `rows`. The earlier implementer is none of
    these: it is not started by this `orch spawn`."""
    me = os.getpid()
    parent = {pid: ppid for pid, ppid, _, _ in rows}
    parent.setdefault(me, os.getppid())
    ancestors = {me}
    pid = me
    while parent.get(pid, 0) > 0 and parent[pid] not in ancestors:
        pid = parent[pid]
        ancestors.add(pid)

    def own(pid):
        if pid in ancestors:
            return True
        seen = set()
        while pid > 0 and pid not in seen:      # a descendant: its parent chain reaches this process
            if pid == me:
                return True
            seen.add(pid)
            pid = parent.get(pid, 0)
        return False

    return own


def probe_processes(wt):
    """Evidence strings for processes whose cwd is inside `wt`, this process, its ancestors and its descendants left out.
    Raises on failure."""
    if os.name == "nt":
        return []
    root = os.path.realpath(wt)
    rows = _cwds()
    own = _orch_own(rows)
    hits = sorted((pid, comm) for pid, ppid, comm, cwd in rows if _inside(os.path.realpath(cwd), root) and not own(pid))
    return ["process %d %s in worktree" % (pid, comm or "?") for pid, comm in hits][:MAX_PROC]


def _git_paths(raw):
    """Paths of `git status --porcelain -z` output (a rename or copy entry is followed by its source path)."""
    out = []
    items = raw.split("\0")
    i = 0
    while i < len(items):
        item = items[i]
        i += 1
        if len(item) < 4:
            continue
        out.append(item[3:])
        if item[0] in "RC" or item[1] in "RC":
            i += 1
    return out


def probe_files(wt, now_ts):
    """Evidence for the newest uncommitted or untracked file of `wt` changed within LIVE_SEC. Raises on failure."""
    r = subprocess.run(["git", "-C", wt, "status", "--porcelain", "-z", "--untracked-files=all"], stdout=subprocess.PIPE,
                       stderr=subprocess.DEVNULL, encoding="utf-8", errors="replace", timeout=GIT_TIMEOUT)
    if r.returncode != 0:
        raise OSError("git status exit %d" % r.returncode)
    best = None
    count = 0
    for rel in _git_paths(r.stdout):
        try:
            mt = os.lstat(os.path.join(wt, rel)).st_mtime
        except OSError:
            continue
        if now_ts - mt <= LIVE_SEC:
            count += 1
            if best is None or mt > best[0]:
                best = (mt, rel)
    if best is None:
        return []
    more = " (+%d more)" % (count - 1) if count > 1 else ""
    return ["uncommitted %s changed %ds ago%s" % (best[1], max(0, int(now_ts - best[0])), more)]


def probe_transcript(task_dir, journal, role, spawn, now_ts, home=None):
    """Evidence from the earlier agent's transcript (usage.harness_state): written within LIVE_SEC, or waiting on its own job."""
    from . import usage
    t_spawn = usage._min_ts(spawn.get("ts"))
    peers = [p for p in (usage._min_ts(journal[i].get("ts")) for r, i in flow.open_spawns(journal).items()
                         if r != role and r.split(":")[0] == role.split(":")[0]) if p is not None]
    state, since = usage.harness_state(home or usage.home_dir(), spawn.get("session"), role, t_spawn, {}, peers,
                                       spawn.get("agent_id"))
    aid = spawn.get("agent_id") or "?"
    if state in ("running", "busy") and since is not None and now_ts - since <= LIVE_SEC:
        return ["transcript written %ds ago (agent %s)" % (max(0, int(now_ts - since)), aid)]
    if state == "waiting":
        return ["agent waiting on its own background job (agent %s)" % aid]
    return []


def check(task_dir, journal, role, now_ts, reused=False, home=None):
    """-> [evidence string]: why the earlier pass of `role` may still be writing in its worktree; [] for none, for a role
    that is not an implementer, a --reused spawn, and a last pass that returned `done`. Never raises.
    Time: typically well under a second. Worst case, all under timeouts: the part-worktree lookup (GIT_TIMEOUT), then
    the transcript read (local files only), then the process and file probes side by side (the longer of LSOF_TIMEOUT
    and GIT_TIMEOUT): about 10 s for `implementer:<part>`, about 5 s for `implementer`."""
    try:
        if reused or role.split(":")[0] != "implementer":
            return []
        spawn, _ = _last_pass(journal, role)
        if spawn is None:
            return []
        return _check(task_dir, journal, role, spawn, now_ts, home)
    except Exception as exc:
        warn_stderr("live writer check: unavailable (%s)" % type(exc).__name__)
        return []


def _check(task_dir, journal, role, spawn, now_ts, home):
    from . import usage
    items = []
    wt = None
    try:
        task_wt = usage._wt_path(task_dir)
        part = role.partition(":")[2]
        if part:
            wt = _part_worktree(task_wt, task_names(task_dir)[1], part)
            if wt is None:
                warn_stderr("live writer check: no worktree found for %s (files and processes not checked)" % role)
        else:
            wt = task_wt
    except Exception as exc:
        warn_stderr("live writer check: worktree unavailable (%s)" % type(exc).__name__)
    try:
        items += probe_transcript(task_dir, journal, role, spawn, now_ts, home)
    except Exception as exc:
        warn_stderr("live writer check: transcript unavailable (%s)" % type(exc).__name__)
    if wt is None:
        return items
    found = {}

    def run(name, fn):
        try:
            found[name] = fn()
        except subprocess.TimeoutExpired:
            warn_stderr("live writer check: %s unavailable (timed out)" % name)
        except Exception as exc:
            warn_stderr("live writer check: %s unavailable (%s)" % (name, (str(exc) or type(exc).__name__)[:100]))

    threads = [threading.Thread(target=run, args=("processes", lambda: probe_processes(wt))),
               threading.Thread(target=run, args=("files", lambda: probe_files(wt, now_ts)))]
    for t in threads:
        t.start()
    for t in threads:
        t.join()
    return items + found.get("processes", []) + found.get("files", [])
