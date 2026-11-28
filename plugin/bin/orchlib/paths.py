"""Task resolution, locking, atomic writes, timestamps, index refresh."""
import json
import os
import re
import shutil
import subprocess
import sys
import tempfile
import unicodedata
import datetime

if os.name == "nt":
    import msvcrt
else:
    import fcntl

BIN_DIR = os.path.dirname(os.path.dirname(os.path.realpath(__file__)))
TEMPLATES_DIR = os.path.normpath(os.path.join(BIN_DIR, "..", "skills", "orchestrate", "templates"))

NOW_RE = re.compile(r"^\d{4}-\d\d-\d\dT\d\d:\d\dZ$")


def decode_text(data):
    """Bytes of a task file or stdin as text: UTF-8 (undecodable bytes kept), a CRLF (written by another tool) read as LF."""
    return data.decode("utf-8", "surrogateescape").replace("\r\n", "\n")


def user_home():
    """The home directory. HOME wins on Windows too (Git Bash and git use it; the tests and scratch runs set only it),
    where Python's own expanduser reads USERPROFILE and ignores HOME. POSIX: exactly os.path.expanduser("~")."""
    if os.name == "nt" and os.environ.get("HOME"):
        return os.environ["HOME"]
    return os.path.expanduser("~")


def expanduser(path):
    """os.path.expanduser with user_home() for a bare `~` and `~/…` (or `~\\…`); a native path comes back on Windows."""
    if os.name == "nt" and (path == "~" or path.startswith(("~/", "~\\"))):
        home = user_home()
        return os.path.normpath(os.path.join(home, path[2:])) if len(path) > 2 else home
    return os.path.expanduser(path)


def native(path):
    """A `/`-separated relative path (what plans, git and `files:` fields use) in the OS's own separators."""
    return path.replace("/", os.sep) if os.sep != "/" else path


def exec_path_dirs():
    """The PATH directories a bare program name may be found in. On Windows: absolute entries only, never the current
    directory (an empty, `.` or relative entry, or one naming the cwd): orch runs with a cloned repository as its cwd,
    and a git.exe or sh.bat at that repository's root must never run as orch's git or sh. Elsewhere PATH as it is."""
    dirs = [d for d in os.environ.get("PATH", os.defpath).split(os.pathsep)]
    if os.name != "nt":
        return dirs
    try:
        cwd = os.path.normcase(os.path.abspath(os.getcwd()))
    except OSError:
        cwd = None
    out, seen = [], set()
    for d in dirs:
        d = d.strip().strip('"')
        if not d or not os.path.isabs(d):
            continue
        key = os.path.normcase(os.path.abspath(d))
        if key == cwd or key in seen:
            continue
        seen.add(key)
        out.append(d)
    return out


def which(name):
    """shutil.which for a bare program name, never answered from the current directory on Windows. Python 3.9-3.11's
    which() puts the cwd first on win32 whatever the environment says (only 3.12 reads NoDefaultCurrentDirectoryInExePath),
    so on Windows orch walks exec_path_dirs() itself, with PATHEXT as which() uses it. Returns an absolute path or None."""
    if os.name != "nt":
        return shutil.which(name)
    exts = [e for e in os.environ.get("PATHEXT", ".COM;.EXE;.BAT;.CMD").split(os.pathsep) if e]
    if any(name.lower().endswith(e.lower()) for e in exts):
        names = [name]
    else:
        names = [name + e for e in exts]
    for d in exec_path_dirs():
        for n in names:
            p = os.path.join(d, n)
            if os.path.isfile(p):
                return os.path.abspath(p)
    return None


def readlink(path):
    """os.readlink without the `\\\\?\\` prefix Windows puts on an absolute target (`\\\\?\\C:\\x` -> `C:\\x`)."""
    target = os.readlink(path)
    if os.name == "nt":
        if target.startswith("\\\\?\\UNC\\"):
            return "\\\\" + target[8:]
        if target.startswith("\\\\?\\"):
            return target[4:]
    return target


def is_link(path):
    """A symlink, or on Windows also a directory junction (os.path.islink is False for one)."""
    if os.path.islink(path):
        return True
    if os.name != "nt":
        return False
    try:
        os.readlink(path)      # reads a junction's target as well (Python 3.8+)
        return True
    except (OSError, ValueError):
        return False


def link_dir(target, link):
    """A link at `link` to the directory `target`. On Windows a directory junction: unlike a symlink it needs no
    privilege or Developer Mode (a junction's target is made absolute). Elsewhere os.symlink(target, link)."""
    if os.name == "nt":
        import _winapi
        _winapi.CreateJunction(os.path.abspath(os.path.join(os.path.dirname(link), target)), link)
    else:
        os.symlink(target, link)


def remove_link(path):
    """Remove a symlink or junction (a directory one too), never what it points at."""
    try:
        os.unlink(path)
    except OSError:
        if os.name != "nt" or not is_link(path):
            raise
        os.rmdir(path)         # a directory link on Windows: RemoveDirectory removes the link, not the target


def sweep_links(folder):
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
                sweep_links(path)
        os.rmdir(folder)
    except OSError:
        pass


class OrchError(Exception):
    """An error with an exit code: 1 usage/validation, 2 refused, 3 internal."""

    def __init__(self, message, code=1):
        Exception.__init__(self, message)
        self.code = code


# One data root for everything orch stores; every orch-owned path below derives from it. ORCH_DATA moves the whole
# root (tasks, logs, cache, the orch-index binary, private files); ORCH_DIR moves only the tasks root. The tasks root
# holds repo folders, ACTIVE.md and LESSONS.md only. (Before the plugin, tasks lived in ~/.claude/orchestrations; a
# compat link there points at TASKS during the migration.)
def data_root():
    return os.environ.get("ORCH_DATA") or os.path.join(user_home(), ".claude", "orch-data")


def orch_root():
    """TASKS: the tasks root. ORCH_DIR overrides it, even when ORCH_DATA is set."""
    return os.environ.get("ORCH_DIR") or os.path.join(data_root(), "tasks")


def logs_dir():
    """LOGS: append-only logs (delegate-hook.jsonl, _agent-usage.jsonl)."""
    return os.path.join(data_root(), "logs")


def cache_dir():
    """CACHE: derived state that can be rebuilt (usage pacing, orch-ui's format dir)."""
    return os.path.join(data_root(), "cache")


def data_bin():
    """DATA_BIN: the orch shim and the orch-index binary."""
    return os.path.join(data_root(), "bin")


def pointer_path():
    """POINTER: a link to the live plugin root, written only by the installed copy (update_pointer)."""
    return os.path.join(data_root(), "plugin")


def private_dir():
    """PRIVATE: the denylist and the dashboard head file."""
    return os.path.join(data_root(), "private")


def docs_store():
    """The private agent-docs store (a local git repo, one dir per repo): AGENTDOCS_STORE, else <data root>/docs."""
    return os.environ.get("AGENTDOCS_STORE") or os.path.join(data_root(), "docs")


def backups_dir():
    return os.path.join(data_root(), "backups")


def denylist_path():
    return os.path.join(private_dir(), "orch-export-denylist.txt")


def claude_home():
    """Claude Code's own config root (projects/, settings.json): ORCH_CLAUDE_HOME, else ~/.claude."""
    return os.environ.get("ORCH_CLAUDE_HOME") or os.path.join(user_home(), ".claude")


def plugins_cache():
    """The tree Claude Code installs plugins into."""
    return os.path.join(user_home(), ".claude", "plugins", "cache")


def _inside(path, root):
    path, root = os.path.realpath(path), os.path.realpath(root)
    return path != root and path.startswith(root.rstrip(os.sep) + os.sep)


def is_live():
    """True iff this code runs from the copy Claude Code installed (inside ~/.claude/plugins/cache/). Every other
    copy (a checkout, a worktree, an archive, a copied tree, a --plugin-dir target) is a development copy."""
    return _inside(BIN_DIR, plugins_cache())


def writes_allowed():
    """The one live-versus-dev decision: the installed copy, or a copy told where to write (ORCH_DIR or ORCH_DATA)."""
    return is_live() or bool(os.environ.get("ORCH_DIR")) or bool(os.environ.get("ORCH_DATA"))


def require_write_allowed():
    if not writes_allowed():
        raise OrchError("development copy: set ORCH_DIR (only the plugin copy installed under ~/.claude/plugins/cache "
                        "writes the real orch data unless told where to write)", 1)


def update_pointer(root):
    """Point POINTER at realpath(root), only when this copy is live and root is this copy's own plugin root.
    A temp link plus os.replace, so readers never see the link missing (on Windows a junction, swapped by two renames:
    see _swap_dir_link_nt). Returns True when the link changed."""
    if not is_live():
        return False
    target = os.path.realpath(root)
    if target != os.path.realpath(os.path.join(BIN_DIR, "..")):
        return False
    link = pointer_path()
    try:
        if readlink(link) == target:
            return False
    except OSError:
        pass
    os.makedirs(os.path.dirname(link), exist_ok=True)
    tmp = "%s.tmp-%d" % (link, os.getpid())
    try:
        remove_link(tmp)
    except OSError:
        pass
    link_dir(target, tmp)
    try:
        if os.name == "nt":
            _swap_dir_link_nt(tmp, link)
        else:
            os.replace(tmp, link)
    except BaseException:
        try:
            remove_link(tmp)
        except OSError:
            pass
        raise
    return True


def _swap_dir_link_nt(tmp, link):
    """Windows: os.replace cannot move a directory link over another (access denied). Move the old link aside, the
    new one in, then drop the old; a failure puts the old one back. Readers can miss the link only between the two
    renames. Anything at `link` that is not a link is left alone (an error, as os.replace onto a directory is)."""
    if not os.path.lexists(link):
        os.rename(tmp, link)
        return
    if not is_link(link):
        raise OSError("%s exists and is not a link" % link)
    old = "%s.old-%d" % (link, os.getpid())
    os.rename(link, old)
    try:
        os.rename(tmp, link)
    except BaseException:
        os.rename(old, link)
        raise
    remove_link(old)


AGENT_PREFIX_RE = re.compile(r"^orch:")


def agent_key(agent_type):
    """Plugin agent names (`orch:<role>`) in today's spelling (`orch-<role>`), before any agent-type comparison, so old
    and new journals share every label. Anything else is returned unchanged (`foo:planner` and `orch:orch-planner`
    match no role). role-cost.py keeps its own copy (it is loaded by path); a test pins the two together."""
    if isinstance(agent_type, str):
        return AGENT_PREFIX_RE.sub("orch-", agent_type, count=1)
    return agent_type


def now():
    fixed = os.environ.get("ORCH_NOW")
    if fixed:
        if not NOW_RE.match(fixed):
            raise OrchError("ORCH_NOW must look like 2026-01-02T03:04Z, got %r" % fixed, 1)
        return fixed
    return datetime.datetime.now(datetime.timezone.utc).strftime("%Y-%m-%dT%H:%MZ")


def tilde(path):
    """Display form: ~/… when the path is under the home directory."""
    home = user_home()
    if home and home != "/":
        p, h = os.path.normcase(path), os.path.normcase(home)
        if p == h or p.startswith(h + os.sep):
            return "~" + path[len(home):].replace(os.sep, "/")       # `~/…` reads the same on every OS
    return path


def task_names(task_dir):
    """(repo, slug) of a task dir: its parent's and its own basename."""
    task_dir = os.path.normpath(task_dir)
    return os.path.basename(os.path.dirname(task_dir)), os.path.basename(task_dir)


REPO_JSON = "repo.json"


def root_commits(repo_root):
    """Every root commit of the repo's HEAD history, oldest first (by committer date, then sha); [] when the repo has
    no commits or isn't a git repo."""
    try:
        res = subprocess.run(["git", "-C", repo_root, "log", "--max-parents=0", "--format=%ct %H", "HEAD"],
                             stdout=subprocess.PIPE, stderr=subprocess.DEVNULL, timeout=15,
                             encoding="utf-8", errors="replace")
    except (OSError, subprocess.SubprocessError):
        return []
    if res.returncode != 0:
        return []
    roots = []
    for line in res.stdout.splitlines():
        parts = line.split()
        if len(parts) == 2 and parts[0].isdigit():
            roots.append((int(parts[0]), parts[1]))
    return [sha for _, sha in sorted(roots)]


def root_commit(repo_root):
    """The oldest root commit (what a new repo.json records), or None."""
    roots = root_commits(repo_root)
    return roots[0] if roots else None


def read_repo_json(folder):
    """(state, root): state is 'absent', 'ok' (root is the recorded commit) or 'bad' (unreadable or malformed)."""
    path = os.path.join(folder, REPO_JSON)
    if not os.path.exists(path):
        return "absent", None
    try:
        with open(path, encoding="utf-8") as fh:
            root = json.load(fh).get("root_commit")
    except (OSError, ValueError, AttributeError):
        return "bad", None
    return ("ok", root) if isinstance(root, str) and root else ("bad", None)


def write_repo_json(folder, root):
    os.makedirs(folder, exist_ok=True)
    write_atomic(os.path.join(folder, REPO_JSON), (json.dumps({"root_commit": root}) + "\n").encode("utf-8"), 0o644)


RESERVED_FOLDERS = ("lessons",)     # `<root>/lessons/` holds the global lesson files: no repo's tasks go there


def _reserved(folder_name):
    """True when folder_name names a RESERVED_FOLDERS entry on a case-insensitive, normalising filesystem (macOS APFS
    by default): `Lessons`, `LESSONS` and a decomposed-Unicode spelling are all `lessons` there (F11)."""
    key = unicodedata.normalize("NFC", folder_name).casefold()
    return any(key == unicodedata.normalize("NFC", r).casefold() for r in RESERVED_FOLDERS)


def repo_folder(repo_root, tasks_dir=None, name=None):
    """The tasks folder name for a repo (D19): its folder name, or `<name>-<first 4 hex of its root commit>` when
    tasks/<name>/repo.json records a different root. A missing repo.json is written once the repo has a root commit;
    a repo with no commits writes nothing and gets the same folder after its first commit. Existing folders are
    never renamed. A recorded root matches when it is any of the repo's roots (a merged-in older history adds a root
    and must not move the repo to a new folder), and every existing folder that could be the repo's is checked before
    anything is created; a new repo.json records the oldest. `name` replaces the repo
    folder's name (`orch init` passes the name it was given). A name in RESERVED_FOLDERS, in any case, is taken (the
    global lessons live in `<root>/lessons/`): the repo gets `<name>-<4 hex of its root commit>`, which needs a commit."""
    tasks_dir = tasks_dir or orch_root()
    name = name or os.path.basename(os.path.normpath(repo_root))
    roots = root_commits(repo_root)
    if not roots:
        if _reserved(name):
            raise OrchError("the folder name %r is reserved (the global lessons live there); the repo needs a first "
                            "commit to get %s-<hex>, or give `orch init` another name" % (name, name), 2)
        return name
    # Find before creating: `name`, then `name-<r[:4]>` for every root r, then any other `name-<4 hex>` folder. A
    # repo that lives in a suffixed folder keeps it when a merge changes its oldest root (F5).
    candidates = [name]
    for r in roots:
        if "%s-%s" % (name, r[:4]) not in candidates:
            candidates.append("%s-%s" % (name, r[:4]))
    derived = len(candidates)
    try:
        listing = sorted(os.listdir(tasks_dir))
    except OSError:
        listing = []
    prefix = name + "-"
    for entry in listing:
        tail = entry[len(prefix):]
        if (entry.startswith(prefix) and len(tail) == 4 and all(c in "0123456789abcdef" for c in tail)
                and entry not in candidates):
            candidates.append(entry)
    states = {}
    matches = []
    for i, candidate in enumerate(candidates):
        if _reserved(candidate):
            continue
        folder = os.path.join(tasks_dir, candidate)
        state, recorded = read_repo_json(folder)
        if state == "bad":
            if i < derived and not matches:
                raise OrchError("unreadable %s in %s" % (REPO_JSON, folder), 3)
            continue
        states[candidate] = state
        if state == "ok" and recorded in roots:
            matches.append(candidate)
    if matches:
        # Several folders record one of the roots (a repo that merged its namesake's history, F6): prefer the one
        # that already holds a task for this repo; otherwise the first in the order above.
        return _folder_with_task_for(tasks_dir, matches, repo_root) if len(matches) > 1 else matches[0]
    # None matches: create `name`, or `name-<oldest[:4]>` when `name` belongs to another repo.
    root = roots[0]
    for candidate in (name, "%s-%s" % (name, root[:4])):
        if not _reserved(candidate) and states.get(candidate) == "absent":
            write_repo_json(os.path.join(tasks_dir, candidate), root)
            return candidate
    raise OrchError("tasks folders %s and %s-%s are taken (reserved or another repo's)" % (name, name, root[:4]), 2)


def _folder_with_task_for(tasks_dir, matches, repo_root):
    """The first of `matches` holding a task whose status.md `repo:` path is repo_root (realpath), else matches[0]."""
    want = os.path.realpath(repo_root)
    for candidate in matches:
        folder = os.path.join(tasks_dir, candidate)
        try:
            slugs = sorted(os.listdir(folder))
        except OSError:
            continue
        for slug in slugs:
            if slug.startswith("."):
                continue
            repo = status_repo_path(os.path.join(folder, slug, "status.md"))
            if repo and os.path.realpath(expanduser(repo)) == want:
                return candidate
    return matches[0]


def status_repo_path(status_file):
    """The `repo:` line of a status.md (a trailing parenthetical dropped), or None."""
    try:
        with open(status_file, encoding="utf-8", errors="replace") as fh:
            text = fh.read()
    except OSError:
        return None
    m = re.search(r"^- repo:[ \t]*(.*)$", text, re.M)
    return re.sub(r"\s*\(.*$", "", m.group(1).strip()) if m else None


def backfill(tasks_dir):
    """Write repo.json for each existing repo folder that has none, from the first task (by name) whose status.md
    `repo:` path exists on disk and has a root commit; the rest are skipped. Dot entries and non-directories are
    never repo folders. Returns {folder: root_commit} for the files written."""
    written = {}
    try:
        names = sorted(os.listdir(tasks_dir))
    except OSError:
        return written
    for name in names:
        folder = os.path.join(tasks_dir, name)
        if name.startswith(".") or not os.path.isdir(folder) or os.path.islink(folder):
            continue
        if read_repo_json(folder)[0] != "absent":
            continue
        for slug in sorted(os.listdir(folder)):
            if slug.startswith("."):
                continue
            repo = status_repo_path(os.path.join(folder, slug, "status.md"))
            repo = expanduser(repo) if repo else None
            if not repo or not os.path.isabs(repo) or not os.path.isdir(repo):
                continue
            root = root_commit(repo)
            if root:
                write_repo_json(folder, root)
                written[name] = root
                break
    return written


def resolve_task(arg, must_exist=True):
    """TASK = absolute dir (or ~/…) or <repo>/<slug> under ORCH_DIR. Returns an absolute dir."""
    if not arg:
        raise OrchError("no task: pass -t TASK (absolute dir or <repo>/<slug>)", 1)
    if arg.startswith("~"):
        arg = expanduser(arg)
    if os.path.isabs(arg):
        path = os.path.normpath(arg)
    else:
        parts = [p for p in arg.replace(os.sep, "/").split("/") if p not in ("", ".")]
        if len(parts) != 2 or ".." in parts:
            raise OrchError("TASK must be an absolute dir or <repo>/<slug>, got %r" % arg, 1)
        path = os.path.join(orch_root(), parts[0], parts[1])
    if must_exist and not os.path.isdir(path):
        raise OrchError("no such task dir: %s" % path, 1)
    return path


class TaskLock(object):
    """An exclusive lock on TASK/.orch.lock around a read-modify-write (fcntl.flock; msvcrt.locking on Windows)."""

    def __init__(self, task_dir):
        self.path = os.path.join(task_dir, ".orch.lock")
        self.fd = None

    def __enter__(self):
        self.fd = os.open(self.path, os.O_RDWR | os.O_CREAT | getattr(os, "O_BINARY", 0), 0o644)
        if os.name == "nt":
            # LK_LOCK gives up after 10 tries a second apart; keep trying, as flock would block.
            while True:
                try:
                    msvcrt.locking(self.fd, msvcrt.LK_LOCK, 1)
                    break
                except OSError:
                    pass
        else:
            fcntl.flock(self.fd, fcntl.LOCK_EX)
        return self

    def __exit__(self, *exc):
        try:
            if os.name == "nt":
                os.lseek(self.fd, 0, os.SEEK_SET)
                msvcrt.locking(self.fd, msvcrt.LK_UNLCK, 1)
            else:
                fcntl.flock(self.fd, fcntl.LOCK_UN)
        finally:
            os.close(self.fd)
        return False


def write_atomic(path, data, mode=None):
    """Write bytes to a temp file in the same dir, then os.replace; keeps the existing mode."""
    if mode is None:
        try:
            mode = os.stat(path).st_mode & 0o7777
        except OSError:
            mode = 0o644
    directory = os.path.dirname(path) or "."
    fd, tmp = tempfile.mkstemp(prefix=".%s.tmp-" % os.path.basename(path), dir=directory)
    try:
        with os.fdopen(fd, "wb") as fh:
            fh.write(data)
            fh.flush()
            os.fsync(fh.fileno())
        os.chmod(tmp, mode)
        os.replace(tmp, path)
    except BaseException:
        try:
            os.unlink(tmp)
        except OSError:
            pass
        raise


def append_bytes(path, data):
    """Append with one os.write; O_APPEND keeps concurrent writers from interleaving. O_BINARY: a bare os.open fd on
    Windows is a text-mode CRT fd, and os.write on it turns every "\n" into "\r\n"."""
    fd = os.open(path, os.O_WRONLY | os.O_APPEND | os.O_CREAT | getattr(os, "O_BINARY", 0), 0o644)
    try:
        written = os.write(fd, data)
        if written != len(data):
            raise OrchError("short write to %s (%d of %d bytes)" % (path, written, len(data)), 3)
    finally:
        os.close(fd)


def ends_with_newline(path):
    try:
        with open(path, "rb") as fh:
            fh.seek(0, os.SEEK_END)
            if fh.tell() == 0:
                return True
            fh.seek(-1, os.SEEK_END)
            return fh.read(1) == b"\n"
    except OSError:
        return True


def refresh_index(warn):
    """Regenerate ACTIVE.md (orch-index.sh). Failure is a warning, never an error."""
    if os.environ.get("ORCH_NO_INDEX") == "1":
        return
    script = os.path.join(BIN_DIR, "orch-index.sh")
    if not os.path.exists(script):
        warn("index not refreshed: %s missing" % script)
        return
    argv = [script]
    if os.name == "nt":
        # Windows can't exec a .sh; Claude Code there runs on Git Bash, which provides bash.
        bash = which("bash")
        if not bash:
            warn("index not refreshed: no bash on PATH")
            return
        argv = [bash, script]
    try:
        res = subprocess.run(argv, stdout=subprocess.DEVNULL, stderr=subprocess.PIPE, timeout=60)
        if res.returncode != 0:
            warn("index refresh failed (rc %d): %s" % (res.returncode, res.stderr.decode("utf-8", "replace").strip()[:200]))
    except (OSError, subprocess.SubprocessError) as exc:
        warn("index refresh failed: %s" % exc)


def warn_stderr(message):
    sys.stderr.write("warning: %s\n" % message)
