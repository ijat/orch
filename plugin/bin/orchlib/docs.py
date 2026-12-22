"""orch docs <verb>: keep a repo's agent/internal docs out of git, in a private store on this machine.

The store (paths.docs_store()) is a local git repo with one directory per repo:
  <store>/<name>/            the repo's private files, at their repo-relative paths
  <store>/<name>/.links      paths symlinked into the checkout (one per line)
  <store>/<name>/.origin     the repo's origin URL when it was registered
  <store>/<name>/.home       the main checkout's path, so a repo without an origin is told from a namesake (resolve_entry)
In the checkout `.agent` points at <store>/<name> and each path in .links is a symlink into `.agent/`.
The layout and the agentdocs.* git-config keys are the ones the older shell tool used, so existing entries keep working.
Commands here work whatever the `agent_docs` setting says: it only gates orch's automatic behaviour, not these verbs.
"""
import ast
import contextlib
import io
import os
import posixpath
import re
import shlex
import shutil
import stat
import subprocess
import sys
import types

from .paths import is_link, link_dir, native, readlink, remove_link, which
from .paths import expanduser
from .paths import OrchError, docs_store, pointer_path, private_dir

PREFIX = "orch docs"
STORE_README = "# Private agent docs store (managed by `orch docs`). Never push to a public remote.\n"
DENY_PATHS_FILE = os.path.join(os.path.dirname(os.path.abspath(__file__)), "docs_deny_paths.txt")


def say(msg):
    print("%s: %s" % (PREFIX, msg))


# -- git plumbing --------------------------------------------------------------------------------

def git(cwd, *args, check=False, stdin=None, errors="replace"):
    """Run git in cwd with an argument list (never a shell string); returns the CompletedProcess (text)."""
    # No -C when cwd is where we already are: inside a git hook GIT_DIR / GIT_INDEX_FILE can be relative to it.
    pre = ["-C", cwd] if cwd and os.path.abspath(cwd) != os.getcwd() else []
    try:
        res = subprocess.run(["git"] + pre + list(args), capture_output=True, encoding="utf-8", errors=errors, input=stdin)
    except OSError as exc:
        raise OrchError("cannot run git: %s" % exc, 1)
    if check and res.returncode != 0:
        raise OrchError("git %s failed: %s" % (" ".join(args[:2]), (res.stderr or res.stdout).strip()), 1)
    return res


def repo_root(cwd):
    res = git(cwd, "rev-parse", "--show-toplevel")
    if res.returncode != 0 or not res.stdout.strip():
        raise OrchError("not in a git repo", 1)
    return native(res.stdout.strip())


def common_dir(cwd):
    res = git(cwd, "rev-parse", "--path-format=absolute", "--git-common-dir")
    if res.returncode != 0 or not res.stdout.strip():
        raise OrchError("not in a git repo", 1)
    return native(res.stdout.strip())


def main_and_home(cwd):
    """(the main checkout, the path an entry records in .home for it). A submodule's main checkout is its own folder,
    which core.worktree in its git dir names. A bare repo has none: the folder around it stands in, and the git dir itself
    is recorded, so two bare repos side by side stay apart."""
    common = common_dir(cwd)
    around = os.path.dirname(common)
    if os.path.basename(common) == ".git":
        return around, around
    tree = git(None, "config", "--file", os.path.join(common, "config"), "core.worktree").stdout.strip()
    if tree:
        top = native(os.path.normpath(os.path.join(common, tree)))
        return top, top
    return around, common


def main_checkout(cwd):
    return main_and_home(cwd)[0]


def origin_url(cwd):
    res = git(cwd, "remote", "get-url", "origin")
    return res.stdout.strip() if res.returncode == 0 else ""


def norm_url(url):
    """github.com:o/r.git, https://github.com/o/r(.git) -> github.com/o/r (lowercase)."""
    u = re.sub(r"^(https?://|ssh://)?(git@)?", "", url or "")
    u = u.replace(":", "/", 1)
    u = re.sub(r"\.git$", "", u)
    u = re.sub(r"/$", "", u)
    return u.lower()


def exclude_local(cwd, path):
    """Add /<path> to <git-common-dir>/info/exclude unless present."""
    f = os.path.join(common_dir(cwd), "info", "exclude")
    os.makedirs(os.path.dirname(f), exist_ok=True)
    line = "/" + path
    text = read_text(f) or ""
    if line in text.split("\n"):
        return
    with open(f, "a", encoding="utf-8", newline="\n") as fh:
        if text and not text.endswith("\n"):
            fh.write("\n")
        fh.write(line + "\n")


def rel_to_agent(path):
    """The relative symlink target from <path> to .agent/<path>."""
    return "../" * (len(path.split("/")) - 1) + ".agent/" + path


# -- the store -----------------------------------------------------------------------------------

def store_init(store):
    os.makedirs(store, exist_ok=True)
    if not os.path.isdir(os.path.join(store, ".git")):
        git(store, "init", "-q", "-b", "main", check=True)
        with open(os.path.join(store, "README.md"), "w", encoding="utf-8", newline="\n") as fh:
            fh.write(STORE_README)
        git(store, "config", "agentdocs.allow", "true", check=True)
        git(store, "add", "README.md", check=True)
        git(store, "commit", "-q", "-m", "store: init", check=True)


def read_text(path):
    try:
        with open(path, encoding="utf-8") as fh:
            return fh.read()
    except (FileNotFoundError, NotADirectoryError):
        return None


def first_line(path):
    return (read_text(path) or "").split("\n")[0].strip()


def entry_origin(entry):
    return first_line(os.path.join(entry, ".origin"))


def entry_home(entry):
    return first_line(os.path.join(entry, ".home"))


def path_key(path):
    return os.path.normcase(os.path.realpath(path))


def differ(entry_url, repo_url):
    """True when both remotes are known and name different repositories."""
    return bool(entry_url and repo_url) and norm_url(entry_url) != norm_url(repo_url)


def resolve_entry(cwd, store):
    """(name, how): the store entry of this checkout and what says so. `link`: the .agent link (this checkout, then the
    main one). `origin`: an equal origin. `home`: the entry records the main checkout. `name`: the folder name, and
    neither side knows anything else. `new`: no entry has that name. `foreign`: one has, and it is another repo's."""
    root = repo_root(cwd)
    main, home = main_and_home(cwd)
    for base in (root, main):
        link = os.path.join(base, ".agent")
        if is_link(link):
            return os.path.basename(readlink(link).rstrip("/\\")), "link"
    origin = origin_url(cwd)
    mine = path_key(home)
    by_origin, by_home = [], []
    for name in sorted(os.listdir(store)) if os.path.isdir(store) else []:
        entry = os.path.join(store, name)
        url, at = entry_origin(entry), entry_home(entry)
        here = bool(at) and path_key(at) == mine
        if origin and url and norm_url(url) == norm_url(origin):
            by_origin.append((not here, name))      # of one remote's entries, the one that records this checkout
        elif here and not differ(url, origin):
            by_home.append((os.path.getmtime(os.path.join(entry, ".home")), name))     # the latest claim
    if by_origin:
        return min(by_origin)[1], "origin"
    if by_home:
        return max(by_home)[1], "home"
    name = os.path.basename(main)
    entry = os.path.join(store, name)
    if not os.path.isdir(entry):
        return name, "new"
    return name, "foreign" if origin or entry_origin(entry) or entry_home(entry) else "name"


def docs_cmd(cwd, root):
    """`orch docs` as it works from the caller's folder: with -C when that is not the checkout's root."""
    return PREFIX if path_key(cwd) == path_key(root) else "%s -C %s" % (PREFIX, shlex.quote(root))


def not_ours(entry, cwd, root):
    """One line for an entry that is another repo's: what it belongs to, and both ways on."""
    name, url = os.path.basename(entry), entry_origin(entry)
    owner = url or entry_home(entry)
    what = ("belongs to %s, not to this repo" % owner if owner else
            "records no remote or folder, so its name alone does not make it this repo's")
    cmd = docs_cmd(cwd, root)
    moved = ("(if its remote moved, correct %s first) " % os.path.join(entry, ".origin")
             if differ(url, origin_url(cwd)) else "")
    return ("store entry '%s' %s. If it is this repo's: %s%s init --name %s; if not: %s init --name <another name>"
            % (name, what, moved, cmd, shlex.quote(name), cmd))


def note_identity(entry, cwd, claim=False):
    """Fill in what an entry does not yet say about the repo just linked to it: .origin when absent, and .home when
    absent, claimed (init --name) or naming a folder that is gone. Nothing for a repo whose remote differs."""
    origin, url = origin_url(cwd), entry_origin(entry)
    if not os.path.isdir(entry) or differ(url, origin):
        return
    if origin and not url:
        with open(os.path.join(entry, ".origin"), "w", encoding="utf-8", newline="\n") as fh:
            fh.write(origin + "\n")
    at = entry_home(entry)
    if claim or not at or not os.path.isdir(at):
        with open(os.path.join(entry, ".home"), "w", encoding="utf-8", newline="\n") as fh:
            fh.write(main_and_home(cwd)[1] + "\n")


def valid_name(name):
    if not name or name in (".", "..") or "/" in name or "\\" in name:
        raise OrchError("invalid store entry name %r" % name, 1)
    return name


def below(root, path):
    """The absolute `path` relative to root, /-separated, found by real path so a home that is a symlink works; None when
    it is outside. Links below the root are not followed."""
    top = path_key(root)
    head, tail = os.path.normpath(path), []
    while path_key(head) != top:
        up, name = os.path.split(head)
        if up == head:
            return None
        tail.append(name)
        head = up
    return "/".join(reversed(tail))


def clean_path(root, p, prefix=""):
    """A repo-relative path from the user's argument, never outside root. A relative one is read from the caller's folder
    (`prefix`: its path below root, as `git rev-parse --show-prefix` gives it)."""
    arg = p.replace("\\", "/") if os.sep == "\\" else p
    rel = None
    if arg:
        rel = below(root, arg) if os.path.isabs(arg) else posixpath.normpath(prefix + arg)
    if rel in (None, "", ".", "..") or rel.startswith("../"):
        raise OrchError("%r is not a path inside the repo" % p, 1)
    return rel


def arg_paths(ctx, root, verb, exists):
    """The verb's path arguments as repo-relative paths. A relative one that does not exist from the caller's folder but
    does at the root is refused with the command for the root file, before anything is done."""
    prefix = git(ctx.cwd, "rev-parse", "--show-prefix").stdout.strip()
    out = []
    for raw in ctx.paths:
        p = clean_path(root, raw, prefix)
        if prefix and not os.path.isabs(raw) and not exists(p):
            try:
                top = clean_path(root, raw)
            except OrchError:
                top = None
            if top and top != p and exists(top):
                raise OrchError("%s does not exist; the one at the repo root is %s: %s %s %s"
                                % (p, top, docs_cmd(ctx.cwd, root), verb, shlex.quote(top)), 1)
        out.append(p)
    return out


def links_of(entry):
    return [ln for ln in (read_text(os.path.join(entry, ".links")) or "").split("\n") if ln]


def repo_relative(p):
    """False for a .links line that could lead outside the checkout."""
    parts = p.split("/")
    return not (os.path.isabs(p) or ".." in parts or "" in parts)


def add_link_entry(entry, p):
    path = os.path.join(entry, ".links")
    text = read_text(path) or ""
    if p in text.split("\n"):
        return
    with open(path, "a", encoding="utf-8", newline="\n") as fh:
        if text and not text.endswith("\n"):
            fh.write("\n")
        fh.write(p + "\n")


def entry_of_root(root):
    """The store entry dir the checkout's .agent link points at (None when it is not a link)."""
    link = os.path.join(root, ".agent")
    return readlink(link) if is_link(link) else None


FILE_LINK_NT = ("on Windows a file link is a symlink, which needs Developer Mode (Settings > System > For "
                "developers) or the Create symbolic links privilege; a directory is linked by a junction, which needs "
                "neither")


def put_link(root, p):
    """<root>/<p> -> .agent/<p> (relative). A directory on Windows: a junction (no privilege needed); a file there:
    a symlink, or an OrchError naming what it needs."""
    full = os.path.join(root, p)
    os.makedirs(os.path.dirname(full), exist_ok=True)
    rel = native(rel_to_agent(p))
    if os.name == "nt" and os.path.isdir(os.path.join(root, ".agent", native(p))):
        link_dir(rel, full)
        return
    try:
        os.symlink(rel, full)
    except OSError as exc:
        if os.name == "nt" and getattr(exc, "winerror", None) == 1314:   # ERROR_PRIVILEGE_NOT_HELD
            raise OrchError("cannot link %s: %s" % (p, FILE_LINK_NT), 1)
        raise


def file_links_possible(where):
    """False on Windows when a file symlink cannot be made here (no privilege): checked before adopt moves anything."""
    if os.name != "nt":
        return True
    probe = os.path.join(where, ".orch-link-probe-%d" % os.getpid())
    try:
        os.symlink("x", probe)
    except OSError:
        return False
    os.unlink(probe)
    return True


def point_agent_link(root, entry):
    """ln -sfn: (re)point <root>/.agent at the entry (a junction on Windows); refuse a real file or directory there."""
    link = os.path.join(root, ".agent")
    if os.path.lexists(link) and not is_link(link):
        raise OrchError("%s exists and is not a symlink" % link, 1)
    if is_link(link):
        remove_link(link)
    link_dir(entry, link)


def ensure_entry(ctx, root):
    """The entry dir of this checkout, running a silent init when .agent is not there yet."""
    entry = entry_of_root(root)
    if entry is None:
        with open(os.devnull, "w", encoding="utf-8", newline="\n") as null, contextlib.redirect_stdout(null):
            cmd_init(ctx)
        entry = entry_of_root(root)
    return entry


# -- verbs ---------------------------------------------------------------------------------------

def cmd_init(ctx):
    store = docs_store()
    store_init(store)
    root = repo_root(ctx.cwd)
    name, how = (ctx.name, "") if ctx.name else resolve_entry(ctx.cwd, store)
    entry = os.path.join(store, valid_name(name))
    if how == "foreign" or differ(entry_origin(entry), origin_url(ctx.cwd)):
        raise OrchError(not_ours(entry, ctx.cwd, root), 1)
    if os.path.lexists(os.path.join(root, ".agent")) and not is_link(os.path.join(root, ".agent")):
        raise OrchError("%s exists and is not a symlink" % os.path.join(root, ".agent"), 1)
    os.makedirs(entry, exist_ok=True)
    open(os.path.join(entry, ".links"), "a", encoding="utf-8", newline="\n").close()
    point_agent_link(root, entry)
    exclude_local(ctx.cwd, ".agent")
    note_identity(entry, ctx.cwd, claim=bool(ctx.name))
    say("%s -> %s" % (os.path.join(root, ".agent"), entry))
    return 0


def cmd_adopt(ctx):
    if not ctx.paths:
        raise OrchError("usage: orch docs adopt <path>...", 1)
    root = repo_root(ctx.cwd)
    paths = arg_paths(ctx, root, "adopt", lambda p: os.path.lexists(os.path.join(root, p)))
    entry = ensure_entry(ctx, root)
    warn_other_origin(entry, ctx.cwd)
    for p in paths:
        full = os.path.join(root, p)
        if p == ".agent" or p.startswith(".agent/"):
            say("%s is the store link itself, skipped" % p)
            continue
        if is_link(full):
            say("%s is already a link, skipped" % p)
            continue
        if not os.path.exists(full):
            say("%s does not exist, skipped" % p)
            continue
        if os.path.lexists(os.path.join(entry, p)):
            raise OrchError("%s already exists in the store; merge it by hand first" % os.path.join(entry, p), 1)
        if not os.path.isdir(full) and not file_links_possible(entry):   # before anything moves
            raise OrchError("%s not adopted: %s" % (p, FILE_LINK_NT), 1)
        if git(root, "ls-files", "--", p).stdout.strip():
            git(root, "rm", "-r", "-q", "--cached", "--", p, check=True)
        os.makedirs(os.path.dirname(os.path.join(entry, p)), exist_ok=True)
        shutil.move(full, os.path.join(entry, p))
        put_link(root, p)
        add_link_entry(entry, p)
        exclude_local(ctx.cwd, p)
        say("adopted %s" % p)
    note_identity(entry, ctx.cwd)
    return 0


def cmd_add(ctx):
    """Link a file that already exists in the store into the checkout and record it in .links."""
    if not ctx.paths:
        raise OrchError("usage: orch docs add <path>...", 1)
    root = repo_root(ctx.cwd)
    entry = ensure_entry(ctx, root)
    warn_other_origin(entry, ctx.cwd)
    rc = 0
    for p in arg_paths(ctx, root, "add", lambda p: os.path.lexists(os.path.join(entry, p))):
        full = os.path.join(root, p)
        if not os.path.lexists(os.path.join(entry, p)):
            say("%s is not in the store, skipped" % p)
            rc = 1
            continue
        if is_link(full):
            say("%s is already a link" % p)
        elif os.path.exists(full):
            say("%s exists as a real file; not replaced (orch docs adopt it, or remove it)" % p)
            rc = 1
            continue
        else:
            put_link(root, p)
            say("linked %s" % p)
        add_link_entry(entry, p)
        exclude_local(ctx.cwd, p)
    if rc == 0:
        note_identity(entry, ctx.cwd)
    return rc


def warn_other_origin(entry, cwd):
    """Only a .agent link can lead here: it is followed, and said."""
    url = entry_origin(entry)
    if differ(url, origin_url(cwd)):
        say("warning: .agent points to store entry '%s', which belongs to %s, not to this repo's remote"
            % (os.path.basename(entry), url))


def cmd_link(ctx):
    store = docs_store()
    root = repo_root(ctx.cwd)
    name, how = resolve_entry(ctx.cwd, store)
    entry = os.path.join(store, name)
    if not os.path.isdir(entry):
        say("no store entry '%s' (orch docs init to create one)" % name)
        return 0
    if how == "foreign":
        say(not_ours(entry, ctx.cwd, root))
        return 0
    warn_other_origin(entry, ctx.cwd)
    point_agent_link(root, entry)
    exclude_local(ctx.cwd, ".agent")
    for p in links_of(entry):
        if not repo_relative(p):
            say("%s in .links is not a repo-relative path, skipped" % p)
            continue
        full = os.path.join(root, p)
        if is_link(full):
            if os.path.exists(full) or not os.path.lexists(os.path.join(entry, p)):
                continue
            remove_link(full)      # leads nowhere while the store has the file: made again
        elif os.path.exists(full):
            say("%s exists as a real file; not replaced (orch docs adopt it, or remove it)" % p)
            continue
        put_link(root, p)
        exclude_local(ctx.cwd, p)
        say("linked %s" % p)
    note_identity(entry, ctx.cwd)
    return 0


def pattern_lines(text):
    """The pattern lines of a list file: everything but blank lines and # comments."""
    return [ln for ln in (text or "").split("\n") if ln.strip() and not ln.lstrip().startswith("#")]


_POSIX_CLASSES = {
    "alpha": "a-zA-Z", "digit": "0-9", "alnum": "a-zA-Z0-9", "upper": "A-Z", "lower": "a-z", "blank": " \\t",
    "space": " \\t\\n\\r\\f\\v", "xdigit": "0-9A-Fa-f", "punct": "!-/:-@\\[-`{-~", "word": "a-zA-Z0-9_",
}


def ere_to_re(pat):
    """Compile one POSIX extended regex line with Python's re: POSIX bracket classes and \\< \\> are translated.
    Raises re.error when it does not compile (callers fail closed)."""
    pat = re.sub(r"\[:(\w+):\]", lambda m: _POSIX_CLASSES.get(m.group(1), m.group(0)), pat)
    pat = pat.replace("\\<", "\\b").replace("\\>", "\\b")
    return re.compile(pat)


def compile_list(lines):
    """(regexes, number of lines that did not compile)."""
    out, bad = [], 0
    for ln in lines:
        try:
            out.append(ere_to_re(ln))
        except re.error:
            bad += 1
    return out, bad


def private_dir_effective():
    """Where the private lists are: ORCH_DOCS_PRIVATE when set (a hook shim sets it itself, from the directory written
    into it at install time), else the private dir under the data root."""
    return os.environ.get("ORCH_DOCS_PRIVATE") or private_dir()


def deny_paths_file():
    """The optional private list that adds path patterns (absent = just the shipped list)."""
    return os.path.join(private_dir_effective(), "agent-docs-deny-paths.txt")


def deny_content_file():
    """The private list of strings that must not enter a repo (absent = the content check is off)."""
    return os.path.join(private_dir_effective(), "agent-docs-deny-content.txt")


def deny_path_lines():
    return pattern_lines(read_text(DENY_PATHS_FILE)) + pattern_lines(read_text(deny_paths_file()))


def deny_path_regexes():
    return compile_list(deny_path_lines())[0]


def cmd_status(ctx):
    store = docs_store()
    root = repo_root(ctx.cwd)
    name, how = resolve_entry(ctx.cwd, store)
    entry = os.path.join(store, name)
    print("repo:  %s" % root)
    note = " (another repo's)" if how == "foreign" else "" if os.path.isdir(entry) else " (none)"
    print("store: %s%s" % (entry, note))
    link = os.path.join(root, ".agent")
    print(".agent -> %s" % readlink(link) if is_link(link) else ".agent: missing")
    if how == "foreign":
        say(not_ours(entry, ctx.cwd, root))
    else:
        warn_other_origin(entry, ctx.cwd)
    if how != "foreign" and os.path.isfile(os.path.join(entry, ".links")):
        for p in links_of(entry):
            full = os.path.join(root, p)
            if is_link(full) and os.path.exists(full):
                print("  ok      %s" % p)
            elif is_link(full):
                print("  BROKEN  %s" % p)
            else:
                print("  MISSING %s" % p)
    pats = deny_path_regexes()
    tracked = [f for f in git(root, "ls-files", "-z").stdout.split("\0") if f and any(r.search(f) for r in pats)]
    if tracked:
        print("private paths still tracked:")
        for f in tracked:
            print("  %s" % f)
    if git(root, "config", "--bool", "agentdocs.allow").stdout.strip() == "true":
        print("(exempt: agentdocs.allow=true)")
    if read_text(deny_content_file()) is None:
        sys.stderr.write("%s: no private content list at %s; the content check is off (the path check is on)\n"
                         % (PREFIX, deny_content_file()))
    return 0


def cmd_list(ctx):
    store = docs_store()
    store_init(store)
    for name in sorted(os.listdir(store)):
        d = os.path.join(store, name)
        if name.startswith(".") or not os.path.isdir(d):
            continue
        print("%-28s %s" % (name, (read_text(os.path.join(d, ".origin")) or "").rstrip("\n")))
    return 0


NO_GLOBAL_IGNORE = ("-c", "core.excludesFile=")     # git then reads no global gitignore, neither named nor default
OS_JUNK = (".ds_store", "thumbs.db")
UNSAVED_NAMES = 5


def saved_when_hidden(rel):
    """What `orch docs commit` saves of the files the global gitignore hides: Markdown, by its store-relative path.
    Settings files can hold keys, so no `settings*.json` belongs here, and a saved secret needs a history rewrite."""
    return rel.lower().endswith(".md")


def untracked(store, *config, **kw):
    """The store's untracked paths, /-separated: with no `ignores` every one, else those `git ls-files` leaves in."""
    res = git(store, *config, "ls-files", "-z", "--others", *kw.get("ignores", ()), check=True, errors="surrogateescape")
    return [f for f in res.stdout.split("\0") if f]


def cmd_commit(ctx):
    store = docs_store()
    store_init(store)
    git(store, "add", "-A", check=True)
    hidden = [f for f in untracked(store, *NO_GLOBAL_IGNORE, ignores=("--exclude-standard",)) if saved_when_hidden(f)]
    if hidden:     # by name, taken literally: the folders' own .gitignore and info/exclude have already had their say
        res = git(store, *NO_GLOBAL_IGNORE, "--literal-pathspecs", "add", "--pathspec-from-file=-",
                  "--pathspec-file-nul", stdin="".join(f + "\0" for f in hidden), errors="surrogateescape")
        if res.returncode != 0:
            raise OrchError("cannot add the hidden Markdown files: %s" % res.stderr.strip(), 1)
    if git(store, "diff", "--cached", "--quiet").returncode == 0:
        say("store clean")
    else:
        git(store, "commit", "-q", "-m", ctx.message or "update", check=True)
        print(git(store, "log", "-1", "--oneline").stdout.rstrip("\n"))
    left = [f for f in untracked(store) if f.rstrip("/").rsplit("/", 1)[-1].lower() not in OS_JUNK]
    if left:
        names = ", ".join(f.encode("utf-8", "replace").decode("utf-8") for f in left[:UNSAVED_NAMES])
        say("%d file%s not saved (git ignores %s; of what your global gitignore hides only *.md is saved): %s%s"
            % (len(left), "" if len(left) == 1 else "s", "it" if len(left) == 1 else "them", names,
               ", ..." if len(left) > UNSAVED_NAMES else ""))
    return 0


def cmd_migrated(ctx):
    root = repo_root(ctx.cwd)
    git(root, "config", "--unset", "agentdocs.mode")   # an unset key is fine: the repo already blocks
    say("%s now blocks" % root)
    return 0


# -- check ---------------------------------------------------------------------------------------

CHECK_USAGE = "usage: orch docs check staged | range -- <git rev args>... | tree [<rev>]"
LIST_MAX = 30
LINE_MAX = 200


def config_all(cwd, key):
    res = git(cwd, "config", "--get-all", key)
    return [ln for ln in res.stdout.split("\n") if ln] if res.returncode == 0 else []


def diff_added_lines(text):
    """[(path, line text)] for every added line of a `git diff -U0` / `git log -p` text (b/ side, fixed prefixes)."""
    out, cur, in_hunk = [], None, False
    for line in text.split("\n"):
        if line.startswith("diff --git ") or line.startswith("diff --cc ") or line.startswith("diff --combined "):
            cur, in_hunk = None, False
        elif line.startswith("@@"):
            in_hunk = True
        elif not in_hunk:
            if line.startswith("+++ "):
                name = line[4:]
                if name.startswith('"'):
                    try:
                        name = ast.literal_eval(name)
                    except (ValueError, SyntaxError):
                        pass
                cur = name[2:] if name.startswith("b/") else None
        elif line.startswith("+") and cur is not None:
            out.append((cur, line[1:]))
    return out


DIFF_FLAGS = ["-U0", "--diff-filter=ACMRT", "--no-color", "--no-ext-diff", "--src-prefix=a/", "--dst-prefix=b/"]


def _names(text):
    return sorted({n.strip("\n") for n in text.split("\0") if n.strip("\n")})


def run_check(mode, args, cwd=None):
    """The path and content check. Returns 0 clean, 1 findings, 2 usage or list errors. Writes only to stderr."""
    err = sys.stderr
    if os.environ.get("AGENTDOCS_ALLOW") == "1":
        err.write("%s check: AGENTDOCS_ALLOW=1, skipped\n" % PREFIX)
        return 0
    if git(cwd, "config", "--bool", "agentdocs.allow").stdout.strip() == "true":
        return 0
    if mode not in ("staged", "range", "tree"):
        err.write(CHECK_USAGE + "\n")
        return 2
    if mode == "range" and not args:
        err.write(CHECK_USAGE + "\n")
        return 2
    rev = args[0] if args else "HEAD"
    if mode == "tree" and (rev.startswith("-") or len(args) > 1):
        err.write(CHECK_USAGE + "\n")
        return 2

    path_res, bad_paths_list = compile_list(deny_path_lines())
    content_lines = pattern_lines(read_text(deny_content_file()))   # absent = no content check
    content_res, bad_content_list = compile_list(content_lines)
    allow_path_res, _ = compile_list(config_all(cwd, "agentdocs.allowPath"))
    allow_content_res, _ = compile_list(config_all(cwd, "agentdocs.allowContent"))
    if bad_paths_list or bad_content_list:   # fail closed: a list that does not compile would silently check less
        err.write("%s check: %d pattern line(s) in the deny lists do not compile; fix them (the check refuses meanwhile)\n"
                  % (PREFIX, bad_paths_list + bad_content_list))
        return 2

    added = []          # "path:text"
    if mode == "staged":
        res = git(cwd, "diff", "--cached", "--name-only", "-z", "--diff-filter=ACMRT")
        paths = _names(res.stdout)
        added = ["%s:%s" % pt for pt in diff_added_lines(git(cwd, "diff", "--cached", *DIFF_FLAGS).stdout)]
    elif mode == "range":
        res = git(cwd, "log", "--format=", "--name-only", "-z", "--diff-filter=ACMRT", *args)
        if res.returncode != 0:
            err.write("%s check: git log failed: %s\n" % (PREFIX, res.stderr.strip()))
            return 2
        paths = _names(res.stdout)
        added = ["%s:%s" % pt for pt in diff_added_lines(git(cwd, "log", "-p", "--format=", *(DIFF_FLAGS + list(args))).stdout)]
    else:
        res = git(cwd, "ls-tree", "-r", "--name-only", "-z", rev)
        if res.returncode != 0:
            err.write("%s check: git ls-tree failed: %s\n" % (PREFIX, res.stderr.strip()))
            return 2
        paths = _names(res.stdout)
        if content_lines:
            gargs = ["grep", "-I", "-n", "-z", "--no-color", "-E"]
            for ln in content_lines:
                gargs += ["-e", ln]
            res = git(cwd, *(gargs + [rev, "--"]))
            if res.returncode > 1:
                err.write("%s check: git grep failed: %s\n" % (PREFIX, res.stderr.strip()))
                return 2
            for rec in res.stdout.split("\n"):
                parts = rec.split("\0", 2)
                if len(parts) == 3:
                    path = parts[0][len(rev) + 1:] if parts[0].startswith(rev + ":") else parts[0]
                    added.append("%s:%s" % (path, parts[2]))

    bad_paths = [p for p in paths if any(r.search(p) for r in path_res) and not any(a.search(p) for a in allow_path_res)]
    if mode == "tree":
        bad_lines = [s for s in added if not any(a.search(s) for a in allow_content_res)]
    else:
        bad_lines = [s for s in added if any(r.search(s) for r in content_res) and not any(a.search(s) for a in allow_content_res)]
    if not bad_paths and not bad_lines:
        return 0

    err.write("%s: private agent docs or private strings would enter this repo.\n" % PREFIX)
    if bad_paths:
        err.write("  Agent/internal doc paths (keep them in the private store: orch docs adopt <path>):\n")
        for p in bad_paths[:LIST_MAX]:
            err.write("    %s\n" % p)
    if bad_lines:
        err.write("  Private strings (home paths, LAN IPs, VM/cluster names):\n")
        for ln in bad_lines[:LIST_MAX]:
            err.write("    %s\n" % ln[:LINE_MAX])
    err.write("  A repo that must keep its docs: git config agentdocs.allow true\n")
    err.write("  A legitimate string: git config --add agentdocs.allowContent '<regex for path:line>'\n")
    if git(cwd, "config", "agentdocs.mode").stdout.strip() == "warn":
        err.write("  (agentdocs.mode=warn: not blocked; migrate this repo with orch docs adopt, then orch docs migrated)\n")
        return 0
    return 1


def cmd_check(ctx):
    if not ctx.paths:
        sys.stderr.write(CHECK_USAGE + "\n")
        return 2
    return run_check(ctx.paths[0], ctx.paths[1:], ctx.cwd)


# -- git hooks -----------------------------------------------------------------------------------

CHECK_HOOKS = ("pre-commit", "pre-push", "post-checkout")      # inside Claude Code these run the orch check
# Every other client-side hook git runs often enough to matter: a global core.hooksPath would hide the repo's own, so
# a pure-sh forwarder chains to it. Not reference-transaction, post-index-change, fsmonitor-watchman (nearly every
# git command fires them).
FORWARD_HOOKS = ("applypatch-msg", "pre-applypatch", "post-applypatch", "pre-merge-commit", "prepare-commit-msg",
                 "commit-msg", "post-commit", "pre-rebase", "post-merge", "post-rewrite", "push-to-checkout",
                 "pre-auto-gc", "sendemail-validate")
HOOK_NAMES = CHECK_HOOKS + FORWARD_HOOKS
SHIM_MARKER = "# orch docs hook"
CHAIN_ENV = "ORCH_HOOK_CHAIN"     # outside Claude Code only: "<name>:<common dir>" while <name>.pre-orch runs,
                                  # "!<name>:<common dir>" while the repo's own hook runs; the Python path never reads it
MISSING_ORCH = "orch docs hook: orch not found; private-docs check skipped"
UNRUNNABLE_ORCH = "orch docs hook: orch cannot start (no working Python 3.9+); private-docs check skipped"
LAUNCHER_PROBE = "--orch-launcher-probe"    # bin/orch: exit 0 when a Python would start, 127 when not; nothing else runs
                                            # (the shims read only 127 as "cannot start": an older launcher answers 1 or 2)


def default_orch_bin():
    """The launcher a shim runs: the stable plugin link under the data root (it follows plugin updates)."""
    return os.path.join(pointer_path(), "bin", "orch")


def chain_sh(name):
    """The pure-sh chain every shim ends with: <name>.pre-orch beside the shim, else the repo's own hook under the git
    common dir, with the arguments and stdin git gave (exec). Never the shim itself. CHAIN_ENV marks the run: a shim
    that finds "<name>:<this repo>" was called again from <name>.pre-orch (a hook that finds the repo's hook with
    `git rev-parse --git-path`) and runs only the repo's own hook; one that finds "!<name>:<this repo>" was called again
    by the repo's own hook and refuses instead of looping. A nested commit in another repo has another key."""
    refuse_unrunnable = (
        '    if [ -e "$T" ] || [ -L "$T" ]; then echo "pre-push: $T exists but can\'t run (dangling link or not '
        'executable); refusing the push" >&2; exit 1; fi\n') if name == "pre-push" else ""
    return (
        '# the common dir: ./.git without a git process when that is plainly it (a forwarder with nothing to run costs one\n'
        '# sh start); every path that goes into the chain key is resolved with pwd -P, so both ways give the same key\n'
        'if [ -z "${GIT_DIR:-}${GIT_COMMON_DIR:-}" ] && [ -d .git ] && [ ! -L .git ] && [ ! -e .git/commondir ]; then G=.git\n'
        'else G=$(git rev-parse --git-common-dir 2>/dev/null) || G=; fi\n'
        'case $0 in */*) P=${0%%/*} ;; *) P=$(dirname "$0") ;; esac\n'
        'if [ -z "${%(env)s:-}" ] && [ ! -e "$P/%(n)s.pre-orch" ] && [ ! -L "$P/%(n)s.pre-orch" ] &&\n'
        '   { [ -z "$G" ] || { [ ! -e "$G/hooks/%(n)s" ] && [ ! -L "$G/hooks/%(n)s" ]; }; }; then exit 0; fi\n'
        'C=$([ -n "$G" ] && cd "$G" 2>/dev/null && pwd -P) || C=\n'
        'D=$(cd "$P" 2>/dev/null && pwd -P) || D=\n'
        'K="%(n)s:$C"\n'
        'case "${%(env)s:-}" in\n'
        '"!$K") echo "orch docs hook: %(n)s: the repo\'s own hook calls this hook again; refusing instead of looping" >&2\n'
        '    exit 1 ;;\n'
        '"$K") T="$C/hooks/%(n)s" N="!$K" ;;\n'
        '*) T="$D/%(n)s.pre-orch" N="$K"\n'
        '    if [ ! -e "$T" ] && [ ! -L "$T" ]; then T="$C/hooks/%(n)s" N="!$K"; fi ;;\n'
        'esac\n'
        '[ -n "$C" ] || [ "$N" = "$K" ] || exit 0\n'
        'if [ ! -f "$T" ] || [ ! -x "$T" ]; then\n'
        '%(refuse)s'
        '    exit 0\n'
        'fi\n'
        '[ "$N" != "$K" ] && [ "$(cd "$C/hooks" 2>/dev/null && pwd -P)" = "$D" ] && exit 0    # the repo hook is this shim\n'
        '%(env)s=$N\n'
        'export %(env)s\n'
        'exec "$T" "$@"\n') % {"n": name, "env": CHAIN_ENV, "refuse": refuse_unrunnable}


def shim_text(name, orch_bin, private):
    """The hook shim. A checking hook (CHECK_HOOKS) runs the orch check only inside Claude Code (CLAUDECODE=1): the
    launcher and the private-list directory are written into it at install time, so nothing in the environment of
    whoever runs `git commit` or `git push` can name another program or another list (the shim sets ORCH_DOCS_PRIVATE
    itself and drops PYTHON* variables); orch chains on from there. When orch is not there, or its launcher
    finds no Python (asked with LAUNCHER_PROBE before the exec, so a chained hook's own 127 is never mistaken for it),
    one line on stderr and the commit goes on. Only the probe's 127 means that: any other answer runs the check (a
    launcher older than the probe starts Python and rejects the flag with 1 or 2; it still checks). Outside Claude Code, and in every forwarder, the shim only chains, in sh: plain git never starts
    Python."""
    claude = ""
    if name in CHECK_HOOKS:
        claude = ('if [ "${CLAUDECODE:-}" = 1 ]; then\n'
                  "    unset PYTHONPATH PYTHONHOME PYTHONSTARTUP\n"
                  "    ORCH=%s\n"
                  '    [ -x "$ORCH" ] || ORCH="$(command -v orch 2>/dev/null)"\n'
                  '    if [ -n "$ORCH" ] && [ -x "$ORCH" ]; then\n'
                  '        "$ORCH" %s >/dev/null 2>&1\n'
                  '        if [ $? -ne 127 ]; then ORCH_DOCS_PRIVATE=%s exec "$ORCH" docs hook %s "$@"; fi\n'
                  '        echo "%s" >&2\n'
                  '    else echo "%s" >&2; fi\n'
                  "fi\n") % (shlex.quote(orch_bin), LAUNCHER_PROBE, shlex.quote(private), name, UNRUNNABLE_ORCH, MISSING_ORCH)
        what = "inside Claude Code runs the orch check (which chains on); elsewhere chains"
    else:
        what = "chains"
    return ("#!/bin/sh\n%s\n"
            "# Written by `orch docs install-hooks`: %s to %s.pre-orch or the repo's own hook.\n"
            "%s%s") % (SHIM_MARKER, what, name, claude, chain_sh(name))


def is_shim(path):
    if os.path.islink(path) or not os.path.isfile(path):
        return False
    text = read_text(path)
    return text is not None and SHIM_MARKER in text.split("\n")[:3]


def describe_hook(path):
    if os.path.islink(path):
        return "a symlink to %s" % readlink(path)
    try:
        with open(path, encoding="utf-8", errors="replace") as fh:
            first = fh.readline().strip()[:80]
        return "a file of %d bytes starting with %r" % (os.path.getsize(path), first)
    except OSError:
        return "an entry that cannot be read"


def write_exec(path, text):
    tmp = path + ".orch-tmp"
    with open(tmp, "w", encoding="utf-8", newline="\n") as fh:
        fh.write(text)
    os.chmod(tmp, 0o755)
    os.replace(tmp, path)


GIT_PATH_RE = re.compile(r"--git-path\s+['\"]?hooks\b")


def warn_line(msg):
    sys.stderr.write("%s: warning: %s\n" % (PREFIX, msg))


def install_hooks(hooks_dir, chain_existing=False, dry_run=False, record=None, orch_bin=None, warn=None, names=HOOK_NAMES):
    """Write the shims for names (default: the checking hooks and the forwarders) into hooks_dir; an older shim (by its
    marker) is rewritten in place. A foreign hook of the same name is refused, or with chain_existing
    renamed to <name>.pre-orch. Returns the changes: [("wrote", path) | ("renamed", from, to)]. Nothing is changed
    when anything has to be refused. With dry_run nothing is changed at all; record(change) is called right after
    each change is made, so a caller can keep a record that survives a failure half way. orch_bin is the launcher
    written into the shims (default: the plugin link under the data root). warn(message) is called once for each
    hook that is kept as <name>.pre-orch and finds the repo's hook with `git rev-parse --git-path hooks` (it will run
    the shim again: outside Claude Code the shim's chain marker handles that, inside it outer_runs(), which Windows
    lacks: there such a commit is refused); default: a line on stderr."""
    orch_bin = os.path.abspath(orch_bin) if orch_bin else default_orch_bin()
    private = private_dir_effective()
    plan = []
    for name in names:
        path = os.path.join(hooks_dir, name)
        pre = path + ".pre-orch"
        if not os.path.lexists(path) or is_shim(path):
            plan.append((name, path, None))
            continue
        if not chain_existing:
            raise OrchError("%s is %s, not an orch hook; use --chain-existing to keep it as %s.pre-orch and chain to it"
                            % (path, describe_hook(path), name), 1)
        if os.path.lexists(pre):
            raise OrchError("%s already exists; cannot keep %s as %s.pre-orch" % (pre, path, name), 1)
        plan.append((name, path, pre))
    if not dry_run:
        os.makedirs(hooks_dir, exist_ok=True)
    changes = []

    def made(change):
        changes.append(change)
        if record and not dry_run:
            record(change)

    warn = warn or warn_line
    for name, path, pre in plan:
        if pre:
            if GIT_PATH_RE.search(read_text(path) or ""):
                warn("%s finds the repo's hook with `git rev-parse --git-path hooks`, which leads back to the orch "
                     "hook; orch then runs only the repo's own hook, except inside Claude Code on Windows, where the "
                     "commit is refused (fix: find the repo's hook under `git rev-parse --git-common-dir`)" % pre)
            if not dry_run:
                os.rename(path, pre)
            made(("renamed", path, pre))
        if pre or read_text(path) != shim_text(name, orch_bin, private) or not os.access(path, os.X_OK):
            if not dry_run:
                write_exec(path, shim_text(name, orch_bin, private))
            made(("wrote", path))
    return changes


def cmd_install_hooks(ctx):
    own = os.path.join(common_dir(ctx.cwd), "hooks") if not ctx.hooks_dir else None
    hooks_dir = os.path.abspath(ctx.hooks_dir) if ctx.hooks_dir else own
    # the repo's own hooks dir needs no forwarders: git runs the repo's hooks from there already
    changes = install_hooks(hooks_dir, ctx.chain_existing, orch_bin=ctx.orch_bin, names=CHECK_HOOKS if own else HOOK_NAMES)
    if not changes:
        say("hooks already installed in %s" % hooks_dir)
    for ch in changes:
        say("%s %s" % (ch[0], " -> ".join(ch[1:])))
    return 0


LAUNCHER = os.path.join(os.path.dirname(os.path.dirname(os.path.realpath(__file__))), "orch")
DEPTH_ENV = "ORCH_DOCS_HOOK_DEPTH"   # a loop breaker only: a value can make a hook refuse, never skip anything
MAX_HOOK_DEPTH = 3                  # unrecognised runs in a row (DEPTH_ENV), or recognised runs above one (outer_runs)
MAX_ANCESTORS = 16


def _cstr(raw):
    return raw.split(b"\0", 1)[0].decode("utf-8", "surrogateescape")


def _macos_process(pid):
    """(executable, argv, cwd) of a process of this user, read from the kernel (libproc and sysctl KERN_PROCARGS2),
    or None. The executable is the file the kernel runs, not argv[0]."""
    import ctypes
    import ctypes.util
    import struct
    libc = ctypes.CDLL(ctypes.util.find_library("c"), use_errno=True)
    libproc = ctypes.CDLL("/usr/lib/libproc.dylib")
    buf = ctypes.create_string_buffer(4096)
    if libproc.proc_pidpath(ctypes.c_int(pid), buf, ctypes.c_uint32(4096)) <= 0:
        return None
    exe = _cstr(buf.raw)
    info = ctypes.create_string_buffer(2352)   # struct proc_vnodepathinfo: cdir = vnode_info (152) + path[1024], rdir
    if libproc.proc_pidinfo(ctypes.c_int(pid), ctypes.c_int(9), ctypes.c_uint64(0), info, ctypes.c_int(2352)) != 2352:
        return None
    cwd = _cstr(info.raw[152:152 + 1024])
    argmax, size = ctypes.c_int(0), ctypes.c_size_t(ctypes.sizeof(ctypes.c_int))
    if libc.sysctl((ctypes.c_int * 2)(1, 8), 2, ctypes.byref(argmax), ctypes.byref(size), None, 0) != 0:   # KERN_ARGMAX
        return None
    args = ctypes.create_string_buffer(argmax.value)
    size = ctypes.c_size_t(argmax.value)
    if libc.sysctl((ctypes.c_int * 3)(1, 49, pid), 3, args, ctypes.byref(size), None, 0) != 0:    # KERN_PROCARGS2
        return None
    raw = args.raw[:size.value]
    if len(raw) < 4:
        return None
    argc = struct.unpack("i", raw[:4])[0]
    rest = raw[4:]
    rest = rest[rest.find(b"\0"):].lstrip(b"\0")      # skip the exec path and its padding
    parts = rest.split(b"\0")
    if argc < 0 or len(parts) < argc:
        return None
    return exe, [p.decode("utf-8", "surrogateescape") for p in parts[:argc]], cwd


def _linux_process(pid):
    base = "/proc/%d" % pid
    try:
        exe = os.readlink(base + "/exe")
        cwd = os.readlink(base + "/cwd")
        with open(base + "/cmdline", "rb") as fh:
            raw = fh.read()
    except OSError:
        return None
    return exe, [p.decode("utf-8", "surrogateescape") for p in raw.split(b"\0")[:-1]], cwd


def process_info(pid):
    """(real executable, exact argv, cwd) of a live process, or None when it cannot be read (then nothing is believed)."""
    try:
        if sys.platform == "darwin":
            return _macos_process(pid)
        if os.path.isdir("/proc/self"):
            return _linux_process(pid)
    except Exception:
        return None
    return None


def ancestors():
    """The pids above this process, nearest first (at most MAX_ANCESTORS); [] when ps cannot be read."""
    try:
        res = subprocess.run(["ps", "-axo", "pid=,ppid="], capture_output=True, encoding="utf-8", errors="replace", timeout=10)
    except (OSError, subprocess.SubprocessError):
        return []
    parent = {}
    for line in res.stdout.splitlines():
        f = line.split()
        if len(f) == 2 and f[0].isdigit() and f[1].isdigit():
            parent[int(f[0])] = int(f[1])
    if res.returncode != 0 or not parent:
        return []
    out, cur = [], os.getppid()
    while cur > 1 and len(out) < MAX_ANCESTORS and cur not in out:
        out.append(cur)
        cur = parent.get(cur, 0)
    return out


def is_outer_hook(info, me, name):
    """True when info is a run of this very orch's `docs hook <name>` in the same directory: the same interpreter
    binary as this process (by the kernel's executable path, not argv[0]), argv[1] is this launcher (an absolute
    path to the same file), then exactly `docs hook <name>`."""
    exe, argv, cwd = info
    if len(argv) < 5 or argv[2:5] != ["docs", "hook", name] or not os.path.isabs(argv[1]):
        return False
    return (os.path.realpath(argv[1]) == os.path.realpath(LAUNCHER) and os.path.realpath(exe) == os.path.realpath(me[0])
            and os.path.realpath(cwd) == os.path.realpath(me[2]))


def outer_runs(name, limit=MAX_HOOK_DEPTH):
    """How many ancestor processes (counted up to limit) are orch's own `docs hook <name>` run for the same directory
    (see is_outer_hook). One or more: such a run checked before it chained, so this run is the hook behind it calling
    the shim again. Nothing in the environment or in a file is believed, so a committer cannot claim this; any process
    that passes is the real orch hook, which runs the full check first. A forged look-alike needs code the kernel runs
    as that interpreter on that launcher (a .pth, sitecustomize or library file), which can rewrite the inner check as
    well. When the process table cannot be read the answer is 0: the check runs again (DEPTH_ENV ends a loop)."""
    me = process_info(os.getpid())
    if not me:
        return 0
    n = 0
    for pid in ancestors():
        info = process_info(pid)
        if info and is_outer_hook(info, me, name):
            n += 1
            if n >= limit:
                break
    return n


def depth_key(name, cwd):
    return "%s:%s" % (name, os.path.realpath(cwd))


def hook_depth(name, cwd):
    """How many runs of this hook for this directory, in a row above this one, found no orch run before them among
    their processes: DEPTH_ENV is "<count>:<name>:<directory>". A value for another hook or directory, or one that
    does not parse, counts 0, so a nested commit in another repository starts again from 0."""
    count, _, key = os.environ.get(DEPTH_ENV, "").partition(":")
    if key != depth_key(name, cwd):
        return 0
    try:
        return max(0, int(count))
    except ValueError:
        return 0


def chain_hook(name, args, cwd, stdin_data=None, reentry=False, depth=None):
    """Run the hook this shim stands in front of: <name>.pre-orch beside it, else the repo's own under the git common
    dir; never the shim itself. Returns its exit code (0 when there is none). <name>.pre-orch may call the shim again
    (a hook that finds the repo's hook with `git rev-parse --git-path hooks/<name>`); that second run finds this one
    among its ancestors (outer_runs) and runs with reentry=True: only the repo's own hook. A run that found no outer
    run passes depth (its own count plus one) in DEPTH_ENV, so the same loop with no process table refuses at
    MAX_HOOK_DEPTH (cmd_hook); a recognised run passes depth=None and leaves DEPTH_ENV as it found it."""
    hooks = git(cwd, "rev-parse", "--git-path", "hooks").stdout.strip()
    shim = os.path.join(os.path.abspath(hooks), name) if hooks else None
    pre = shim + ".pre-orch" if shim else None
    if not reentry and pre and os.path.lexists(pre):
        target = pre
    else:
        target = os.path.join(common_dir(cwd), "hooks", name)
    if not os.path.lexists(target):
        return 0
    if shim and os.path.realpath(target) == os.path.realpath(shim):
        return 0
    if not (os.path.isfile(target) and os.access(target, os.X_OK)):
        if name == "pre-push":   # present but not runnable: fail closed rather than skip the repo's checks
            sys.stderr.write("pre-push: %s exists but can't run (dangling link or not executable); refusing the push\n" % target)
            return 1
        return 0
    env = dict(os.environ)
    if depth is not None:
        env[DEPTH_ENV] = "%d:%s" % (depth, depth_key(name, cwd))
    argv = [target] + list(args)
    if os.name == "nt":     # CreateProcess cannot run a script: sh execs it, which honours its `#!` line (python, node, an
        argv = [which("sh") or "sh", "-c", 'exec "$0" "$@"'] + argv     # .exe) as git does, and runs a bare sh script
    try:
        return subprocess.run(argv, input=stdin_data, encoding="utf-8", errors="replace",
                              env=env).returncode
    except OSError as exc:
        sys.stderr.write("%s hook: cannot run %s: %s\n" % (PREFIX, target, exc))
        return 1


def re_entering_pre_orch(name, cwd):
    """The <name>.pre-orch beside the shim when it finds the repo's hook with `git rev-parse --git-path hooks`, else
    None (for the refusal message only)."""
    hooks = git(cwd, "rev-parse", "--git-path", "hooks").stdout.strip()
    pre = os.path.join(os.path.abspath(hooks), name + ".pre-orch") if hooks else None
    return pre if pre and GIT_PATH_RE.search(read_text(pre) or "") else None


def hook_pre_push(args, cwd, reentry, depth):
    data = sys.stdin.read()
    if reentry:
        return chain_hook("pre-push", args, cwd, stdin_data=data, reentry=True)
    remote = args[0] if args else ""
    for line in data.split("\n"):
        f = line.split()
        if len(f) < 4:
            continue
        lref, lsha, rsha = f[0], f[1], f[3]
        if not re.fullmatch(r"[0-9a-f]{40,64}", lsha) or not re.fullmatch(r"[0-9a-f]{40,64}", rsha):
            sys.stderr.write("pre-push: unexpected input from git for %s; refusing the push\n" % lref)
            return 1
        if set(lsha) == {"0"}:    # deleting a ref
            continue
        if set(rsha) == {"0"} or git(cwd, "cat-file", "-e", rsha + "^{commit}").returncode != 0:
            revs = [lsha, "--not", "--remotes=%s" % remote]     # new ref: commits not on this remote yet
        else:
            revs = ["%s..%s" % (rsha, lsha)]
        if run_check("range", revs, cwd) != 0:
            sys.stderr.write("pre-push: refused (orch docs) for %s. Nothing was pushed.\n" % lref)
            return 1
    return chain_hook("pre-push", args, cwd, stdin_data=data, depth=depth + 1)


def cmd_hook(ctx):
    if not ctx.paths or ctx.paths[0] not in CHECK_HOOKS:
        raise OrchError("usage: orch docs hook pre-commit | pre-push <remote> <url> | post-checkout <old> <new> <flag>", 2)
    name, args = ctx.paths[0], ctx.paths[1:]
    # Re-entry first: DEPTH_ENV bounds only runs that found no orch run above them; a recognised run is bounded by
    # the number of orch runs above it, so a nested commit in another repository is never refused.
    outer = outer_runs(name)
    if outer >= MAX_HOOK_DEPTH:
        sys.stderr.write("%s hook: %s: %d orch runs of it for this directory are already above this one (the hook "
                         "behind the shim keeps calling the shim again); refusing instead of looping\n"
                         % (PREFIX, name, outer))
        return 1
    depth = hook_depth(name, ctx.cwd)
    if not outer and depth >= MAX_HOOK_DEPTH:
        sys.stderr.write("%s hook: %s was called %d hooks deep (a hook behind the shim calls the shim again and the "
                         "outer orch run could not be found among its processes); refusing instead of looping\n"
                         % (PREFIX, name, depth))
        pre = re_entering_pre_orch(name, ctx.cwd)
        if pre:
            sys.stderr.write("  %s finds the repo's hook with `git rev-parse --git-path hooks/%s`, which is this shim "
                             "again; fix: find it as \"$(git rev-parse --git-common-dir)/hooks/%s\"\n" % (pre, name, name))
        return 1
    if name == "pre-push":
        return hook_pre_push(args, ctx.cwd, outer > 0, depth)
    if outer:    # the hook behind this shim called it again: the check already ran
        return chain_hook(name, args, ctx.cwd, reentry=True)
    if name == "pre-commit":
        if run_check("staged", [], ctx.cwd) != 0:
            return 1
        return chain_hook(name, args, ctx.cwd, depth=depth + 1)
    if len(args) >= 3 and args[2] == "1":    # a branch checkout: a fresh clone or a new worktree gets its links
        try:
            sub = types.SimpleNamespace(dir=None, paths=[], name=None, message=None, hooks_dir=None, chain_existing=False)
            with open(os.devnull, "w", encoding="utf-8", newline="\n") as null, contextlib.redirect_stdout(null), contextlib.redirect_stderr(null):
                cmd_link(Ctx(sub))
        except (Exception, SystemExit):
            pass
    return chain_hook(name, args, ctx.cwd, depth=depth + 1)


# -- one switch: enable / disable ------------------------------------------------------------------

RECORD_KEY = "agent_docs_hooks"


def git_global(*args):
    """git config --global ... (GIT_CONFIG_GLOBAL is honoured by git itself); returns the CompletedProcess."""
    return git(None, "config", "--global", *args)


def hooks_record():
    from . import settings
    rec = settings.load(warn=False).get(RECORD_KEY)
    return rec if isinstance(rec, dict) else None


def save_record(rec):
    from . import settings
    settings.update({RECORD_KEY: rec})


def global_hooks_path():
    """(raw value or None, expanded directory or None) of git's global core.hooksPath."""
    res = git_global("--get", "core.hooksPath")
    raw = res.stdout.rstrip("\n") if res.returncode == 0 else None
    return raw, (os.path.abspath(expanduser(raw)) if raw else None)


DRY_VERBS = {"wrote": "write", "renamed": "rename"}


def step(ctx, text):
    if ctx.dry_run:
        verb, _, rest = text.partition(" ")
        text = "would %s %s" % (DRY_VERBS.get(verb, verb), rest)
    say(text)


def block_step(ctx, value):
    """Re-render the managed CLAUDE.md block, printing what install-instructions prints; a refusal (hand-written rules,
    damaged markers) is reported, not fatal. Returns True when the file changed (or would). Without --file, a global
    CLAUDE.md that has no block in `inject` mode is not touched."""
    from . import instructions
    if not ctx.claude_md and instructions.left_to_user():
        return False
    ns = types.SimpleNamespace(file=ctx.claude_md, uninstall=False, replace_existing=False, dry_run=ctx.dry_run,
                               overrides={"agent_docs": value})
    buf = io.StringIO()
    try:
        with contextlib.redirect_stdout(buf):
            instructions.cmd_install_instructions(ns, [])
    except OrchError as exc:
        sys.stdout.write(buf.getvalue())
        say("CLAUDE.md block not updated: %s" % exc)
        return False
    out = buf.getvalue()
    sys.stdout.write(out)
    return bool(out.strip()) and "nothing to do" not in out


def cmd_enable(ctx):
    from . import settings
    from .paths import data_root, require_write_allowed
    if not ctx.dry_run:
        require_write_allowed()
    rec = hooks_record()
    fresh = rec is None
    if fresh:
        raw, hdir = global_hooks_path()
        if raw is not None:
            rec = {"dir": hdir, "prev": raw, "set_hooks_path": False, "created_dir": False, "renamed": [], "wrote": [], "complete": False}
        else:
            rec = {"dir": os.path.join(data_root(), "git-hooks"), "prev": None, "set_hooks_path": False, "created_dir": False,
                   "renamed": [], "wrote": [], "complete": False}
    hdir = rec["dir"]
    changed = False
    # (a) the setting, and the record first: whatever happens next, disable can undo it
    if settings.get("agent_docs") != "on":
        step(ctx, "set agent_docs on")
        changed = True
    if not ctx.dry_run:
        if fresh or settings.get("agent_docs") != "on":
            settings.update({"agent_docs": "on", RECORD_KEY: rec})
    # (b) the managed block
    changed = block_step(ctx, "on") or changed
    # (c) the global git hooks
    if not os.path.isdir(hdir):
        step(ctx, "create %s" % hdir)
        changed = True
        if not ctx.dry_run:
            os.makedirs(hdir, exist_ok=True)
            rec["created_dir"] = True
            save_record(rec)

    def record(change):
        if change[0] == "renamed":
            rec["renamed"].append({"from": change[1], "to": change[2]})
        elif change[1] not in rec["wrote"]:     # an upgrade rewrites a shim it already wrote
            rec["wrote"].append(change[1])
        save_record(rec)

    for change in install_hooks(hdir, chain_existing=True, dry_run=ctx.dry_run, record=record):
        step(ctx, "%s %s" % (change[0], " -> ".join(change[1:])))
        changed = True
    if rec["prev"] is None and not rec["set_hooks_path"]:
        step(ctx, "set the global git hooks path to %s" % hdir)
        changed = True
        if not ctx.dry_run:
            res = git_global("core.hooksPath", hdir)
            if res.returncode != 0:
                raise OrchError("cannot set the global git hooks path: %s" % res.stderr.strip(), 1)
            rec["set_hooks_path"] = True
            save_record(rec)
    if not ctx.dry_run and not rec["complete"]:
        rec["complete"] = True
        save_record(rec)
    say("enable: %s" % ("would change the above" if ctx.dry_run and changed else "nothing to do" if not changed else "done (hooks in %s)" % hdir))
    return 0


def cmd_disable(ctx):
    from . import settings
    if not ctx.dry_run:
        from .paths import require_write_allowed
        require_write_allowed()
    rec = hooks_record()
    changed = False
    # (a) the setting; the record stays until the hooks are undone
    if settings.get("agent_docs") != "off":
        step(ctx, "set agent_docs off")
        changed = True
        if not ctx.dry_run:
            settings.update({"agent_docs": "off"})
    # (b) the managed block, rendered with the section dropped
    changed = block_step(ctx, "off") or changed
    # (c) undo exactly what was recorded, in reverse
    if rec:
        hdir = rec.get("dir")
        raw, now = global_hooks_path()
        if rec.get("set_hooks_path"):
            if now is not None and hdir and os.path.abspath(now) == os.path.abspath(hdir):
                step(ctx, "unset the global git hooks path (it was unset before)")
                changed = True
                if not ctx.dry_run:
                    git_global("--unset", "core.hooksPath")
            else:
                say("left the global git hooks path alone: it is not the one orch set")
        for path in reversed(rec.get("wrote", [])):
            if is_shim(path):
                step(ctx, "remove %s" % path)
                changed = True
                if not ctx.dry_run:
                    os.unlink(path)
        for mv in reversed(rec.get("renamed", [])):
            src, dst = mv.get("from"), mv.get("to")
            if src and dst and os.path.lexists(dst) and not os.path.lexists(src):
                step(ctx, "renamed %s -> %s" % (dst, src))
                changed = True
                if not ctx.dry_run:
                    os.rename(dst, src)
            elif src and dst and os.path.lexists(dst):
                say("left %s alone: %s exists again" % (dst, src))
        if rec.get("created_dir") and hdir and os.path.isdir(hdir) and not os.listdir(hdir):
            step(ctx, "remove the empty directory %s" % hdir)
            changed = True
            if not ctx.dry_run:
                os.rmdir(hdir)
        if not ctx.dry_run:
            settings.update(delete=[RECORD_KEY])
        else:
            changed = True
    say("disable: %s" % ("would change the above" if ctx.dry_run and changed else "nothing to do" if not changed else "done"))
    return 0


# -- session nudge -------------------------------------------------------------------------------

NUDGE_NAMES = 5
NUDGE_CANDIDATES = ("CLAUDE.md", "CLAUDE.local.md", "AGENTS.md", "GEMINI.md", "STATE.md", "DECISIONS.md", "HANDOFF.md",
                    "docs/STATE.md", "docs/DECISIONS.md")


def _nested_worktree(root):
    """True when root is a linked worktree whose main checkout contains it (orch's .claude/worktrees/*). Reads the
    .git file and the commondir file; no git process."""
    dotgit = os.path.join(root, ".git")
    if not os.path.isfile(dotgit):
        return False
    try:
        first = (read_text(dotgit) or "").split("\n")[0]
        if not first.startswith("gitdir:"):
            return False
        gitdir = os.path.normpath(os.path.join(root, first[len("gitdir:"):].strip()))
        common = (read_text(os.path.join(gitdir, "commondir")) or "").strip()
        if not common:
            return False
        main = os.path.dirname(os.path.normpath(os.path.join(gitdir, common)))
        return os.path.realpath(root).startswith(os.path.realpath(main).rstrip("/\\") + os.sep)
    except OSError:
        return False


def missing_line(cwd, root):
    """The line for a checkout that lacks links its store entry lists, or None; a link that leads nowhere counts as
    lacking. A checkout with no .agent link and no entry of its folder's name or recorded path starts no process."""
    entry = entry_of_root(root)
    if entry is not None and not os.path.isdir(entry):      # a dangling .agent: the entry `orch docs link` would use
        entry = os.path.join(docs_store(), os.path.basename(entry.rstrip("/\\")))
    elif entry is None:
        if os.path.lexists(os.path.join(root, ".agent")):
            return None
        store, mine = docs_store(), path_key(root)
        homes = (entry_home(os.path.join(store, n)) for n in (os.listdir(store) if os.path.isdir(store) else []))
        if not (os.path.isdir(os.path.join(store, os.path.basename(root)))
                or any(at and path_key(at) == mine for at in homes)):
            return None
        name, how = resolve_entry(root, store)
        entry = os.path.join(store, name)
        if how == "foreign":
            return ("%s: agent docs may be missing here: %s. After claiming it, run `%s link` and read the linked files"
                    % (PREFIX, not_ours(entry, cwd, root), docs_cmd(cwd, root)))
    missing = [p for p in links_of(entry) if repo_relative(p) and os.path.lexists(os.path.join(entry, p))
               and not os.path.exists(os.path.join(root, p))]
    if not missing:
        return None
    more = " (and %d more)" % (len(missing) - NUDGE_NAMES) if len(missing) > NUDGE_NAMES else ""
    return ("%s: agent docs of this repo are missing here: %s%s \u2014 restore them: %s link \u2014 then read them, "
            "they were not loaded" % (PREFIX, ", ".join(missing[:NUDGE_NAMES]), more, docs_cmd(cwd, root)))


def real_files_line(cwd, root):
    """The line naming agent docs that are real files here, or None."""
    hits = []
    for rel in NUDGE_CANDIDATES:
        try:
            if stat.S_ISREG(os.lstat(os.path.join(root, rel)).st_mode):
                hits.append(rel)
        except OSError:
            pass
    if not hits:
        return None
    tracked = bool(git(root, "ls-files", "-z", "--", *hits).stdout.strip("\0"))
    return "%s: agent docs here are not in the private store: %s \u2014 move them: %s adopt %s%s" % (
        PREFIX, ", ".join(hits), docs_cmd(cwd, root), " ".join(hits),
        " (tracked: commit the removal afterwards)" if tracked else "")


def session_nudge(cwd):
    """The SessionStart context lines about this checkout's agent docs, or None: docs that are real files here (not links
    into the private store), and links the store entry lists that are gone. Reads and stats only: it never moves or
    creates anything. The common no-hit path starts no process."""
    root = os.path.abspath(cwd)
    while not os.path.exists(os.path.join(root, ".git")):
        parent = os.path.dirname(root)
        if parent == root:
            return None
        root = parent
    if _nested_worktree(root):
        return None
    lines = [ln for ln in (real_files_line(cwd, root), missing_line(cwd, root)) if ln]
    if not lines or git(root, "config", "--bool", "agentdocs.allow").stdout.strip() == "true":
        return None
    return "\n".join(lines)


VERBS = {
    "init": cmd_init, "adopt": cmd_adopt, "add": cmd_add, "link": cmd_link, "status": cmd_status,
    "list": cmd_list, "commit": cmd_commit, "migrated": cmd_migrated,
    "check": cmd_check, "hook": cmd_hook, "install-hooks": cmd_install_hooks,
    "enable": cmd_enable, "disable": cmd_disable,
}


class Ctx:
    def __init__(self, ns):
        self.cwd = os.path.abspath(ns.dir or os.getcwd())
        self.paths = list(ns.paths or [])
        self.name = ns.name
        self.message = ns.message
        self.hooks_dir = ns.hooks_dir
        self.orch_bin = getattr(ns, "orch_bin", None)
        self.chain_existing = ns.chain_existing
        self.dry_run = getattr(ns, "dry_run", False)
        self.claude_md = getattr(ns, "claude_md", None)


def cmd_docs(ns, extra):
    verb = ns.verb or "status"
    if ns.paths and verb not in ("adopt", "add", "check", "hook"):
        raise OrchError("%s takes no positional argument" % verb, 1)
    return VERBS[verb](Ctx(ns))


def register(add):
    sp = add("docs", cmd_docs,
             "private agent-docs store: init | adopt PATH... | add PATH... | link | status | list | commit [-m MSG] | migrated"
             " | check staged|range|tree | hook NAME [ARGS] | install-hooks [--dir D] [--chain-existing]"
             " | enable [--dry-run] | disable [--dry-run]")
    sp.add_argument("verb", nargs="?", choices=list(VERBS), default=None,
                    help="init: register this repo and create .agent | adopt: move paths into the store and link them back"
                         " | add: link a path already in the store | link: (re)create .agent and every link (fresh clone,"
                         " worktree) | status: links, broken links, private paths still tracked | list: every repo in the"
                         " store | commit: commit the store | migrated: drop agentdocs.mode so the hooks block again | check: the path"
                         " and content check (staged; range -- <rev args>; tree [rev]) | hook: what a git hook shim runs"
                         " (pre-commit, pre-push, post-checkout; inside Claude Code only) | install-hooks: write the shims into the"
                         " repo's hooks dir (--dir: also forwarders for every other client-side hook) | enable:"
                         " the one switch on (setting, CLAUDE.md block, global git hooks; run it again to upgrade them) | disable: undo exactly what enable recorded")
    sp.add_argument("paths", nargs="*", metavar="PATH")
    sp.add_argument("--name", default=None, help="init: the store entry name, claiming it when it exists (default: from .agent, origin, the recorded folder, or the directory)")
    sp.add_argument("-m", dest="message", default=None, help="commit: the store commit message")
    sp.add_argument("-C", dest="dir", default=None, help="run as if started in DIR")
    sp.add_argument("--dir", dest="hooks_dir", default=None, help="install-hooks: the hooks directory (default: the repo's)")
    sp.add_argument("--dry-run", dest="dry_run", action="store_true", help="enable, disable: print each change, make none")
    sp.add_argument("--file", dest="claude_md", default=None, help="enable, disable: the CLAUDE.md to re-render (default: the global one)")
    sp.add_argument("--orch-bin", dest="orch_bin", default=None,
                    help="install-hooks: the orch launcher the shims run (default: the plugin link under the data root)")
    sp.add_argument("--chain-existing", dest="chain_existing", action="store_true",
                    help="install-hooks: keep a foreign hook as <name>.pre-orch and chain to it")
