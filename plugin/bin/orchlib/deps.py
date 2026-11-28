"""orch deps add|list|check|remove: where a repo's dependency is pinned, and whether that memory is stale.

One file, `<data root>/deps/deps.json` (under ORCH_DIR alone: `<ORCH_DIR>/.orch-deps/deps.json`, so a scratch run never
touches the real one), keyed by the dependent repo's main checkout:

    {"v": 1, "repos": {"<main checkout real path>": {"<name>": {"path", "remote", "file", "line", "value", "sha256", "at"}}}}

orch reads the pin line and hashes the manifest itself; the caller only says where to look. `check` compares the file's
hash with the stored one and writes nothing. The store is written atomically under a lock, owner-only; an unreadable
file is never overwritten (writers exit 2, readers say so). Independent of the `project_agents` setting; no history.
"""
import hashlib
import json
import os
import re

from . import current
from .paths import OrchError, TaskLock, data_root, now, require_write_allowed, write_atomic

NAME_RE = re.compile(r"^[A-Za-z0-9._@/+-]{1,100}$")
CONTROL_RE = re.compile(r"[\x00-\x1f\x7f]")
VALUE_MAX = 300
REMOTE_MAX = 300
PATH_MAX = 1000
READ_MAX = 8 * 1024 * 1024      # the largest manifest add will read for its line


def store_dir():
    if os.environ.get("ORCH_DATA"):
        return os.path.join(data_root(), "deps")
    if os.environ.get("ORCH_DIR"):
        return os.path.join(os.environ["ORCH_DIR"], ".orch-deps")
    return os.path.join(data_root(), "deps")


def store_path():
    return os.path.join(store_dir(), "deps.json")


def _fail(message):
    return OrchError(message, 2)


def _load():
    """The store's object ({"v":1,"repos":{}} when the file is missing); exit 2 when it cannot be read as one."""
    path = store_path()
    try:
        with open(path, encoding="utf-8") as fh:
            data = json.load(fh)
    except FileNotFoundError:
        return {"v": 1, "repos": {}}
    except (OSError, ValueError) as exc:
        raise _fail("%s is not readable (%s); nothing was changed"
                    % (path, str(exc).splitlines()[0] if str(exc) else type(exc).__name__))
    ok = isinstance(data, dict) and data.get("v") == 1 and isinstance(data.get("repos"), dict) and all(
        isinstance(entries, dict) and all(isinstance(e, dict) for e in entries.values())
        for entries in data["repos"].values())
    if not ok:
        raise _fail("%s is not a deps store (v 1); nothing was changed" % path)
    return data


def _repo_key(repo, need_git):
    """The dependent repo's main checkout, from the checkout or any of its worktrees."""
    if not repo or CONTROL_RE.search(repo):
        raise _fail("a repo path is needed")
    real = os.path.realpath(repo)
    if os.path.isdir(real):
        root = current.git_root(real)
        if root:
            return root
    if need_git:
        raise _fail("%s is not inside a git repository" % repo)
    return real


def _clean_text(label, text, limit):
    if CONTROL_RE.search(text) or len(text) > limit:
        raise _fail("%s must be at most %d characters with no control characters" % (label, limit))
    return text


def _resolve_file(repo_root, rel):
    """(real path, normalised relative name) of a regular file inside the repo; None when `rel` names none."""
    if not rel or CONTROL_RE.search(rel):
        return None
    if os.path.isabs(rel) or rel[0] in "/\\" or re.match(r"^[A-Za-z]:", rel):
        return None
    norm = os.path.normpath(rel)
    if norm == ".." or norm.startswith(".." + os.sep) or norm == ".":
        return None
    base = os.path.realpath(repo_root)
    real = os.path.realpath(os.path.join(base, norm))
    if not current.inside(os.path.normcase(real), os.path.normcase(base)) or real == base:
        return None
    if not os.path.isfile(real):
        return None
    return real, norm.replace(os.sep, "/")


def _hash_file(path):
    h = hashlib.sha256()
    try:
        with open(path, "rb") as fh:
            for chunk in iter(lambda: fh.read(1 << 16), b""):
                h.update(chunk)
    except OSError:
        return None
    return h.hexdigest()


def _write(data):
    folder = store_dir()
    os.makedirs(folder, mode=0o700, exist_ok=True)
    write_atomic(store_path(), (json.dumps(data, indent=2, sort_keys=True) + "\n").encode("utf-8"), mode=0o600)


def _name(ns, need=True):
    name = ns.name
    if name is None:
        if need:
            raise _fail("a dependency name is needed")
        return None
    if not NAME_RE.match(name):
        raise _fail("a dependency name is 1 to 100 of A-Za-z0-9._@/+- (got %r)" % name)
    return name


def _add(ns):
    name = _name(ns)
    if ns.dep_path is None or ns.file is None or ns.line is None:
        raise _fail("add needs --path, --file and --line")
    if not re.fullmatch(r"[0-9]{1,9}", ns.line) or int(ns.line) < 1:
        raise _fail("--line is a 1-based line number (got %r)" % ns.line)
    line_no = int(ns.line)
    dep_path = os.path.abspath(_clean_text("--path", ns.dep_path, PATH_MAX))
    remote = _clean_text("--remote", ns.remote, REMOTE_MAX) if ns.remote is not None else ""
    require_write_allowed()
    root = _repo_key(ns.repo, True)
    found = _resolve_file(root, ns.file)
    if not found:
        raise _fail("--file must be a regular file inside the repo, as a relative path (got %r)" % ns.file)
    real, rel = found
    try:
        size = os.path.getsize(real)
        if size > READ_MAX:
            raise _fail("%s is larger than %d bytes" % (rel, READ_MAX))
        with open(real, "rb") as fh:
            raw = fh.read(READ_MAX + 1)
    except OSError as exc:
        raise _fail("cannot read %s: %s" % (rel, exc.strerror or type(exc).__name__))
    lines = raw.splitlines()
    if line_no > len(lines):
        raise _fail("%s has %d lines; line %d does not exist" % (rel, len(lines), line_no))
    text = lines[line_no - 1].decode("utf-8", "replace")
    if ns.value is not None:
        if not ns.value or ns.value not in text:
            raise _fail("--value does not occur on line %d of %s" % (line_no, rel))
        value = _clean_text("--value", ns.value, VALUE_MAX)
    else:
        value = CONTROL_RE.sub(" ", text).strip()[:VALUE_MAX]
    entry = {"path": dep_path, "remote": remote, "file": rel, "line": line_no, "value": value,
             "sha256": hashlib.sha256(raw).hexdigest(), "at": now()}
    folder = store_dir()
    os.makedirs(folder, mode=0o700, exist_ok=True)
    with TaskLock(folder):
        data = _load()
        data["repos"].setdefault(root, {})[name] = entry
        _write(data)
    print("%s: pinned in %s line %d" % (name, rel, line_no))
    return 0


def _entries(data, root=None):
    repos = data["repos"]
    if root is None:
        return repos
    return {root: repos[root]} if root in repos else {}


def _list(ns):
    data = _load()
    root = _repo_key(ns.repo, False) if ns.repo else None
    repos = _entries(data, root)
    if ns.json:
        print(json.dumps({"repos": repos}, sort_keys=True))
        return 0
    for repo in sorted(repos):
        for name in sorted(repos[repo]):
            e = repos[repo][name]
            print("%s  %s  %s:%s  %s" % (repo, name, e.get("file", "?"), e.get("line", "?"), e.get("value", "")))
    return 0


def _check(ns):
    if not ns.repo:
        raise _fail("check needs a repo")
    name = _name(ns, need=False)
    data = _load()
    root = _repo_key(ns.repo, False)
    entries = data["repos"].get(root, {})
    if name is not None and name not in entries:
        raise _fail("%s is not remembered for %s" % (name, root))
    out = []
    for n in sorted(entries) if name is None else [name]:
        e = entries[n]
        found = _resolve_file(root, e.get("file", ""))
        if not found:
            status = "missing"
        else:
            status = "unchanged" if _hash_file(found[0]) == e.get("sha256") else "changed"
        out.append({"name": n, "status": status, "file": e.get("file"), "line": e.get("line"),
                    "value": e.get("value"), "path_exists": os.path.exists(e.get("path") or "")})
    if ns.json:
        print(json.dumps({"repo": root, "entries": out}, sort_keys=True))
    else:
        for item in out:
            print("%s: %s (%s line %s)" % (item["name"], item["status"], item["file"], item["line"]))
    return 0


def _remove(ns):
    name = _name(ns)
    require_write_allowed()
    root = _repo_key(ns.repo, False)
    folder = store_dir()
    os.makedirs(folder, mode=0o700, exist_ok=True)
    with TaskLock(folder):
        data = _load()
        entries = data["repos"].get(root, {})
        if name not in entries:
            raise _fail("%s is not remembered for %s" % (name, root))
        del entries[name]
        if not entries:
            del data["repos"][root]
        _write(data)
    print("%s: removed" % name)
    return 0


VERBS = {"add": _add, "list": _list, "check": _check, "remove": _remove}


def cmd_deps(ns, extra):
    if ns.action == "list":
        if ns.name is not None:
            raise _fail("list takes at most a repo")
    elif ns.action == "check":
        pass
    elif ns.repo is None:
        raise _fail("%s needs a repo" % ns.action)
    return VERBS[ns.action](ns)


def register(add):
    sp = add("deps", cmd_deps, "remember where a dependency is pinned and say when that is stale: add REPO NAME --path P --file F --line N"
                               " | list [REPO] | check REPO [NAME] | remove REPO NAME")
    sp.add_argument("action", choices=list(VERBS))
    sp.add_argument("repo", nargs="?", default=None, metavar="REPO")
    sp.add_argument("name", nargs="?", default=None, metavar="NAME")
    sp.add_argument("--path", dest="dep_path", default=None, help="add: where the dependency lives on this machine")
    sp.add_argument("--remote", default=None, help="add: the dependency's remote URL")
    sp.add_argument("--file", default=None, help="add: the manifest that pins it, relative to the repo")
    sp.add_argument("--line", default=None, help="add: the 1-based line of the pin")
    sp.add_argument("--value", default=None, help="add: the pin text on that line (default: the line)")
    sp.add_argument("--json", action="store_true", help="list, check: JSON")
