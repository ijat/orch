"""orch prune: erase the artifacts of finished tasks, by hand or once a day from a session start.

`orch prune` (dry run) lists the finished tasks whose `artifacts/` folder holds something removable, with the bytes an erase
would free, and the git repos found under the tasks root (never touched). `orch prune --apply --task <repo>/<slug>` (repeatable)
erases those tasks' artifacts; `orch prune --auto` does the same for every merged task whose end is more than 30 days old
(setting `artifact_autoprune`, default on). The SessionStart branch of `orch hook session` starts `--auto` detached, at most
once a day (`auto_trigger`).

What an erase removes, on both paths: every file and link inside the task's `artifacts/` except regular files whose name ends
`.md` (case-insensitive), which stay with the folders on their paths; folders left empty go too. Links are unlinked, never
followed. This is a recursive delete in a user-writable folder, so each target must pass, before anything is removed: the
resolved path is exactly `<task dir>/artifacts`, it is not a link, the mount table can be read (macOS `/sbin/mount`, Linux
`/proc/self/mountinfo`; anywhere else it is refused), no mount point equals or lies under it, and no folder under it has another
`st_dev`. The walk re-checks `st_dev` per folder. A manual `--apply` erases nothing at all when any named task is refused; `--auto`
refuses per task. Every erase and every refusal is one line of `<logs>/prune.jsonl`.

In a development copy told only ORCH_DIR the stamp, lock and log live under `<ORCH_DIR>/.cache` and `<ORCH_DIR>/.logs`, as the
session records live under `<ORCH_DIR>/.sessions`: a scratch run never touches the real data root.
"""
import datetime
import json
import os
import re
import stat
import subprocess
import sys
import time

from . import settings
from . import status as st
from .paths import BIN_DIR, OrchError, cache_dir, logs_dir, orch_root, require_write_allowed, write_atomic, writes_allowed

AUTO_DAYS = 30
STAMP_SECONDS = 24 * 3600
STALE_LOCK_SECONDS = 3600
TASK_RE = re.compile(r"^[^/\\\0]+/[^/\\\0]+$")
GIT_DEPTH = 4
TIME_FORMATS = ("%Y-%m-%dT%H:%M:%SZ", "%Y-%m-%dT%H:%MZ", "%Y-%m-%dT%H:%M:%S.%fZ")


def finished_states():
    """The states of a finished task: dashboard.FINISHED, the pane's list (imported late: the SessionStart hook loads this module)."""
    from . import dashboard
    return dashboard.FINISHED


class Refused(Exception):
    """A check failed; nothing (more) is removed for this target. `partial` is what a walk had removed when it stopped."""

    def __init__(self, reason, partial=None):
        Exception.__init__(self, reason)
        self.reason, self.partial = reason, partial


# -- where the stamp, the lock and the log live ---------------------------------------------------------------

def _scoped(kind, default):
    """`<ORCH_DIR>/.<kind>` when only ORCH_DIR is set (a development copy), else the data root's folder."""
    if os.environ.get("ORCH_DIR") and not os.environ.get("ORCH_DATA"):
        return os.path.join(os.environ["ORCH_DIR"], "." + kind)
    return default()


def state_dir():
    return _scoped("cache", cache_dir)


def log_path():
    return os.path.join(_scoped("logs", logs_dir), "prune.jsonl")


def stamp_path():
    return os.path.join(state_dir(), "prune-auto.stamp")


def lock_path():
    return os.path.join(state_dir(), "prune-auto.lock")


def enabled():
    """The setting `artifact_autoprune`, read without any warning on stderr (the hook must print nothing)."""
    default, allowed = settings.SETTINGS["artifact_autoprune"]
    value = settings.load(warn=False).get("artifact_autoprune")
    return (value if value in allowed else default) == "on"


# -- time ---------------------------------------------------------------------------------------------------

def _epoch(text):
    if not isinstance(text, str):
        return None
    for fmt in TIME_FORMATS:
        try:
            return datetime.datetime.strptime(text, fmt).replace(tzinfo=datetime.timezone.utc).timestamp()
        except ValueError:
            pass
    return None


def _utc(now):
    return datetime.datetime.fromtimestamp(now, datetime.timezone.utc).strftime(TIME_FORMATS[0])


# -- the mount table ----------------------------------------------------------------------------------------

def parse_mount_output(text):
    """Mount points from macOS `mount` output (`<dev> on <path> (<opts>)`): the path is between the first ` on ` and the last ` (`."""
    out = []
    for line in text.splitlines():
        if " on " not in line or " (" not in line:
            continue
        head = line.rsplit(" (", 1)[0]
        out.append(head.split(" on ", 1)[1])
    return out


def parse_mountinfo(text):
    """Mount points from /proc/self/mountinfo (field 5, with the octal escapes undone)."""
    out = []
    for line in text.splitlines():
        parts = line.split(" ")
        if len(parts) > 5:
            out.append(re.sub(r"\\([0-7]{3})", lambda m: chr(int(m.group(1), 8)), parts[4]))
    return out


def read_mounts():
    """The mount points of this machine, or None when they cannot be read (then every erase is refused)."""
    try:
        if sys.platform == "darwin":
            done = subprocess.run(["/sbin/mount"], stdout=subprocess.PIPE, stderr=subprocess.DEVNULL, timeout=15)
            found = parse_mount_output(done.stdout.decode("utf-8", "replace")) if done.returncode == 0 else []
        elif sys.platform.startswith("linux"):
            with open("/proc/self/mountinfo", encoding="utf-8", errors="replace") as fh:
                found = parse_mountinfo(fh.read())
        else:
            return None
    except (OSError, subprocess.SubprocessError):
        return None
    return found or None


# -- one task -----------------------------------------------------------------------------------------------

def _journal_end(task_dir):
    """(outcome, ts epoch) of the latest `task_end` line of journal.jsonl (`kind` or the old `event` key), else None."""
    best = None
    try:
        with open(os.path.join(task_dir, "journal.jsonl"), encoding="utf-8", errors="replace") as fh:
            for n, line in enumerate(fh):
                if "task_end" not in line:
                    continue
                try:
                    rec = json.loads(line)
                except ValueError:
                    continue
                if not isinstance(rec, dict) or "task_end" not in (rec.get("kind"), rec.get("event")):
                    continue
                at = _epoch(rec.get("ts"))
                if at is None:
                    continue
                if best is None or (at, n) >= (best[1], best[2]):
                    best = (rec.get("outcome"), at, n)
    except OSError:
        return None
    return (best[0], best[1]) if best else None


def task_facts(repo, slug, task_dir):
    """The task's state, whether it counts as merged, and its end time (epoch; None when unknown)."""
    status_file = os.path.join(task_dir, "status.md")
    try:
        state = st.classify(st.read_text_like_index(status_file), task_dir)
        mtime = os.lstat(status_file).st_mtime
    except OSError:
        return {"task": "%s/%s" % (repo, slug), "dir": task_dir, "state": "unknown", "merged": False, "end": None}
    end = _journal_end(task_dir)
    finished = state in finished_states()
    if end is not None:
        merged, at = end[0] == "merged", end[1]
    else:
        merged, at = state == "merged", mtime
    return {"task": "%s/%s" % (repo, slug), "dir": task_dir, "state": state, "merged": merged and finished, "end": at}


def check_target(task_dir, mounts):
    """None when `<task dir>/artifacts` may be erased, else the reason it may not."""
    target = os.path.join(task_dir, "artifacts")
    if os.path.islink(target):
        return "artifacts is a link"
    real = os.path.realpath(target)
    if real != os.path.join(os.path.realpath(task_dir), "artifacts"):
        return "not the task's own artifacts folder"
    if not os.path.isdir(real):
        return "artifacts is not a folder"
    if mounts is None:
        return "the mount table cannot be read here"
    prefix = real.rstrip(os.sep) + os.sep
    for point in mounts:
        if point == real or point.startswith(prefix):
            return "a mount point lies at or under it (%s)" % point
    try:
        dev = os.lstat(real).st_dev
        if os.lstat(task_dir).st_dev != dev:
            return "it is on another file system than its task folder"
        for root, dirs, _ in os.walk(real, followlinks=False):
            for path in [root] + [os.path.join(root, d) for d in dirs]:
                if os.lstat(path).st_dev != dev:
                    return "another file system under it (%s)" % path
    except OSError as exc:
        return "cannot read it (%s)" % exc.strerror
    return None


def walk(real, apply):
    """Bottom-up over `real`: remove every file and link but the `.md` files, then the folders that end up empty
    (`apply`), or only count them. Returns {bytes, files, kept_md}; raises Refused (with the counts so far) when a
    folder is on another device or cannot be read. Links are unlinked, never followed."""
    dev = os.lstat(real).st_dev
    got = {"bytes": 0, "files": 0, "kept_md": 0}
    for root, dirs, names in os.walk(real, topdown=False, followlinks=False):
        try:
            if os.lstat(root).st_dev != dev:
                raise Refused("another file system under it (%s)" % root, dict(got))
        except OSError as exc:
            raise Refused("cannot read %s (%s)" % (root, exc.strerror), dict(got))
        for name in names:
            path = os.path.join(root, name)
            try:
                info = os.lstat(path)
                if stat.S_ISREG(info.st_mode) and name.lower().endswith(".md"):
                    got["kept_md"] += 1
                    continue
                if apply:
                    os.unlink(path)
            except OSError:
                continue
            got["bytes"] += info.st_size if stat.S_ISREG(info.st_mode) else 0
            got["files"] += 1
        for name in dirs:
            path = os.path.join(root, name)
            if os.path.islink(path):
                try:
                    if apply:
                        os.unlink(path)
                except OSError:
                    continue
                got["files"] += 1
            elif apply:
                try:
                    os.rmdir(path)
                except OSError:
                    pass     # not empty: it holds a kept .md file
    if apply:
        try:
            os.rmdir(real)
        except OSError:
            pass
    return got


def survey(root, mounts, now, want=None):
    """One dict per task dir that has an `artifacts` folder and that `want(info)` accepts (all, by default): its facts, the
    removable amounts, and `refused` (the reason a check fails, else None). Only the accepted tasks' folders are walked."""
    from . import dashboard
    out = []
    for repo, slug, task_dir in dashboard.task_dirs(root):
        if not os.path.lexists(os.path.join(task_dir, "artifacts")):
            continue
        info = task_facts(repo, slug, task_dir)
        info["age_days"] = None if info["end"] is None else max(0, int((now - info["end"]) // 86400))
        info["auto"] = bool(info["merged"] and info["end"] is not None and now - info["end"] > AUTO_DAYS * 86400)
        info["bytes"] = info["files"] = info["kept_md"] = 0
        info["refused"] = None
        if want is not None and not want(info):
            continue
        info["refused"] = check_target(task_dir, mounts)
        if info["refused"] is None:
            try:
                info.update(walk(os.path.join(os.path.realpath(task_dir), "artifacts"), False))
            except Refused as exc:
                info["refused"] = exc.reason
        out.append(info)
    return out


def git_repos(root):
    """Folders under the tasks root (depth <= 4, outside any `artifacts/`) that hold a `.git`: reported, never touched."""
    found = []
    base_depth = root.rstrip(os.sep).count(os.sep)
    for here, dirs, names in os.walk(root, followlinks=False):
        if ".git" in dirs or ".git" in names:
            found.append(here)
        depth = here.count(os.sep) - base_depth
        dirs[:] = sorted(d for d in dirs if d not in ("artifacts", ".git") and depth < GIT_DEPTH
                         and not os.path.islink(os.path.join(here, d)))
    return found


def _log(line):
    """One JSON line appended to prune.jsonl (the only thing a run writes besides the erase)."""
    try:
        path = log_path()
        os.makedirs(os.path.dirname(path), exist_ok=True)
        fd = os.open(path, os.O_WRONLY | os.O_APPEND | os.O_CREAT | getattr(os, "O_BINARY", 0), 0o600)
        try:
            os.write(fd, (json.dumps(line, sort_keys=True) + "\n").encode("utf-8"))
        finally:
            os.close(fd)
    except OSError:
        pass


def erase(info, mode, mounts, now):
    """Erase one task's artifacts (`info` from `survey`), logging the erase or the refusal. Returns (got, reason): the
    amounts removed (None when nothing was) and the reason it was refused (None when it was not)."""
    reason = check_target(info["dir"], mounts)
    got = None
    if reason is None:
        try:
            got = walk(os.path.join(os.path.realpath(info["dir"]), "artifacts"), True)
        except Refused as exc:
            reason, got = exc.reason, exc.partial
    if got and (got["files"] or got["bytes"]):
        _log(dict(got, ts=_utc(now), mode=mode, task=info["task"]))
    else:
        got = None
    if reason is not None:
        _log({"ts": _utc(now), "mode": mode, "task": info["task"], "refused": reason})
    return got, reason


# -- the automatic run --------------------------------------------------------------------------------------

def _take_lock(path, now):
    """True when this run holds the lock (created O_EXCL; one older than an hour is stale and replaced)."""
    os.makedirs(os.path.dirname(path), mode=0o700, exist_ok=True)
    for _ in range(2):
        try:
            os.close(os.open(path, os.O_CREAT | os.O_EXCL | os.O_WRONLY | getattr(os, "O_BINARY", 0), 0o600))
            return True
        except FileExistsError:
            try:
                if now - os.lstat(path).st_mtime <= STALE_LOCK_SECONDS:
                    return False
                os.unlink(path)
            except OSError:
                return False
    return False


def auto_run(now=None, mounts=None, out=print):
    """`orch prune --auto`, the daily run: remove the links earlier renames left (`rename.clean`), then erase the
    artifacts of every merged task whose end is over 30 days old, unless that is switched off. 0 always."""
    now = time.time() if now is None else now
    if not writes_allowed():
        out("prune --auto: a development copy told nowhere to write (set ORCH_DIR)")
        return 0
    try:
        from . import rename        # not at the top: the session hook loads this module
        rename.clean(out)
    except Exception as exc:
        out("prune --auto: the links of earlier renames were not looked at: %s" % exc)
    if not enabled():
        out("prune --auto: the setting artifact_autoprune is off")
        return 0
    lock = lock_path()
    if not _take_lock(lock, now):
        out("prune --auto: another run holds the lock")
        return 0
    try:
        mounts = read_mounts() if mounts is None else mounts
        total = 0
        for info in survey(orch_root(), mounts, now, want=lambda i: i["auto"]):
            got, reason = erase(info, "auto", mounts, now)
            if reason is not None:
                out("refused %s: %s" % (info["task"], reason))
            if got:
                total += got["bytes"]
                out("erased %s: %s in %d file(s), kept %d .md" % (info["task"], _size(got["bytes"]), got["files"], got["kept_md"]))
        out("prune --auto: %s freed" % _size(total))
    finally:
        try:
            os.unlink(lock)
        except OSError:
            pass
    return 0


def _links_left():
    try:
        from . import rename
        return rename.may_clean()
    except Exception:
        return False


def auto_trigger(payload, env=None, spawn=None, now=None):
    """From the SessionStart hook: start `orch prune --auto` detached when writes are allowed, the setting is on or a
    rename left a link, and the stamp is over 24 hours old (the stamp is rewritten first, so two session starts launch one run). Returns whether a run was
    started. Never raises, prints nothing, never waits."""
    try:
        if not isinstance(payload, dict) or payload.get("hook_event_name") != "SessionStart":
            return False
        if payload.get("agent_id") or payload.get("agent_type"):
            return False
        if not writes_allowed() or not (enabled() or _links_left()):
            return False
        if not (sys.platform == "darwin" or sys.platform.startswith("linux")):
            return False        # no mount table to read here (read_mounts): the run would only log refusals
        now = time.time() if now is None else now
        stamp = stamp_path()
        try:
            if now - os.lstat(stamp).st_mtime < STAMP_SECONDS:
                return False
        except OSError:
            pass
        os.makedirs(os.path.dirname(stamp), mode=0o700, exist_ok=True)
        write_atomic(stamp, (_utc(now) + "\n").encode("utf-8"), mode=0o600)
        os.utime(stamp, (now, now))
        (spawn or _spawn)()
        return True
    except BaseException:  # fail open
        return False


def _spawn():
    subprocess.Popen([sys.executable, os.path.join(BIN_DIR, "orch"), "prune", "--auto"], stdin=subprocess.DEVNULL,
                     stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL, start_new_session=True, close_fds=True)


# -- the command ---------------------------------------------------------------------------------------------

def _size(n):
    for unit in ("B", "KB", "MB", "GB"):
        if n < 1024 or unit == "GB":
            return "%d B" % n if unit == "B" else "%.1f %s" % (n, unit)
        n /= 1024.0


def cmd_prune(ns, extra):
    now = time.time()
    names = list(getattr(ns, "task_sub", None) or []) + ([ns.task] if ns.task else [])     # `--task` is repeatable here; `-t` before the command is one more
    if ns.auto:
        if ns.apply or names or ns.json:
            raise OrchError("usage: orch prune --auto (alone)", 1)
        return auto_run(now)
    if ns.apply and not names:
        raise OrchError("usage: orch prune --apply --task <repo>/<slug> [--task ...] (nothing is erased without a named task)", 2)
    for name in names:
        if not TASK_RE.match(name) or name.split("/")[0] in (".", "..") or name.split("/")[1] in (".", ".."):
            raise OrchError("bad task name %r: use <repo>/<slug>" % name, 1)
    root = orch_root()
    mounts = read_mounts()
    wanted = set(names)
    rows = survey(root, mounts, now, want=lambda i: (i["task"] in wanted) if ns.apply else (i["state"] in finished_states() and (not wanted or i["task"] in wanted)))
    if ns.apply:
        return _apply(rows, names, mounts, now)
    shown = [r for r in rows if r["state"] in finished_states() and (not wanted or r["task"] in wanted)]
    listed = [r for r in shown if r["files"] or r["refused"]]
    md_only = len(shown) - len(listed)
    auto = [r for r in listed if r["auto"] and not r["refused"]]
    repos = git_repos(root)
    if ns.json:
        print(json.dumps({"tasks": [{k: r[k] for k in ("task", "state", "bytes", "files", "kept_md", "age_days", "merged", "auto", "refused")}
                                    for r in listed],
                          "total_bytes": sum(r["bytes"] for r in listed if not r["refused"]),
                          "auto_bytes": sum(r["bytes"] for r in auto), "auto_tasks": [r["task"] for r in auto],
                          "md_only": md_only, "git_repos": repos}, sort_keys=True))
        return 0
    for r in sorted(listed, key=lambda r: (r["end"] or 0, r["task"])):
        note = "  refused: %s" % r["refused"] if r["refused"] else ("  [auto]" if r["auto"] else "")
        age = "?" if r["age_days"] is None else "%dd" % r["age_days"]
        print("%s  %s  %s  %s%s" % (r["task"], _size(r["bytes"]), r["state"], age, note))
    for path in repos:
        print("not touched: %s" % path)
    print("total: %d task(s), %s removable; the auto run would erase %d task(s), %s; %d more hold only .md files (kept)"
          % (len(listed), _size(sum(r["bytes"] for r in listed if not r["refused"])), len(auto), _size(sum(r["bytes"] for r in auto)), md_only))
    return 0


def _apply(rows, names, mounts, now):
    require_write_allowed()
    by_name = dict((r["task"], r) for r in rows)
    problems = []
    for name in names:
        info = by_name.get(name)
        if info is None:
            problems.append("%s: no such task, or it has no artifacts folder" % name)
        elif info["state"] not in finished_states():
            problems.append("%s: not finished (%s)" % (name, info["state"]))
            _log({"ts": _utc(now), "mode": "manual", "task": name, "refused": "not finished (%s)" % info["state"]})
        elif info["refused"]:
            problems.append("%s: refused: %s" % (name, info["refused"]))
            _log({"ts": _utc(now), "mode": "manual", "task": name, "refused": info["refused"]})
    if problems:
        raise OrchError("nothing erased:\n  " + "\n  ".join(problems), 2)
    total, failed = 0, []
    for name in dict.fromkeys(names):
        got, reason = erase(by_name[name], "manual", mounts, now)
        if reason is not None:
            failed.append("%s: refused: %s" % (name, reason))
        if got:
            total += got["bytes"]
            print("erased %s: %s in %d file(s), kept %d .md" % (name, _size(got["bytes"]), got["files"], got["kept_md"]))
        elif reason is None:
            print("%s: nothing to erase (only .md files)" % name)
    print("freed %s" % _size(total))
    if failed:
        raise OrchError("stopped:\n  " + "\n  ".join(failed), 2)
    return 0


def register(add):
    sp = add("prune", cmd_prune, "erase finished tasks' artifacts (keeps .md files): dry run; --apply --task <repo>/<slug> (repeatable); --auto (merged, over 30 days)",
             task_append=True)
    sp.add_argument("--json", action="store_true")
    sp.add_argument("--apply", action="store_true", help="erase the artifacts of the tasks named with --task (needs at least one)")
    sp.add_argument("--auto", action="store_true", help="erase the artifacts of every merged task whose end is over 30 days old (what the session hook starts daily)")
