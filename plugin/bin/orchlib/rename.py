"""orch rename OLD NEW: a project folder and everything orch keeps about it, under its new name.

`survey` reads everything and returns what would change and every reason to refuse; the preview prints it and writes
nothing. A by-hand rename (OLD gone, or a link to NEW) and a half-done run are surveyed from the disk, so the same
command finishes them. `apply` surveys, saves a backup and works through STEPS; each step looks at the disk first, so a
run that stopped anywhere is finished by the same command, and `orch rename NEW OLD --apply` is the undo. `clean`
(`orch rename --clean`, and the daily run) removes the links an earlier run left, once no session needs them.

Every run that changes something leaves `<backups>/rename-<stamp>/` with files.tgz (the files as they were) and
rename.json, which later runs read:
{"v": 1, "old": PATH, "new": PATH, "moves": [{"kind": "folder|tasks|docs|claude|checkin", "from": PATH, "to": PATH}],
 "links": [{"path": PATH, "target": PATH, "serves": PATH, "sessions": [ID]}], "finished": UTC or null}
`links` are the links the run leaves for live sessions; `serves` is the project folder OLD, for a chat link too.
"""
import contextlib
import datetime
import glob
import io
import json
import os
import re
import subprocess
import tarfile
import types
import unicodedata

from . import deps, docs, lessons, memory, pa_store, sessionfacts, sessions, taskmap, usage
from . import status as st
from .memory import encode
from .paths import (REPO_JSON, OrchError, TaskLock, _reserved, backups_dir, claude_home, data_root, denylist_path,
                    docs_store, expanduser, is_link, is_live, now, orch_root, read_repo_json, readlink, refresh_index,
                    remove_link, root_commits, status_repo_path, tilde, user_home, warn_stderr, write_atomic)

ON_WINDOWS = os.name == "nt"
ENCODED_LIMIT = 200           # Claude Code shortens a longer folder name its own way
REPO_DEPTH = 3
SKIP_DIRS = (".git", "node_modules", "target")
GENERATED = ("LESSONS.md", "map.md", "ACTIVE.md", REPO_JSON, ".orch.lock", ".DS_Store")
WORKING = ("in_progress", "waiting")
GIT_TIMEOUT = 30
STORES = (("tasks", "task files"), ("docs", "docs files"), ("sessions", "session records"),
          ("agents", "project-agent records"), ("deps", "dependency list"), ("map", "map log"))


def under(path, root):
    """`path` is `root` or lies in it (as text: both are canonical)."""
    return path == root or path.startswith(root.rstrip(os.sep) + os.sep)


def first_parts(path, like):
    """As many leading parts of `path` as `like` has."""
    return os.sep.join(path.split(os.sep)[:like.count(os.sep) + 1])


def swap(path, old, new):
    """`path` with its `old` prefix replaced by `new`."""
    return new + path[len(old):] if under(path, old) else path


def listdir(folder):
    try:
        return sorted(os.listdir(folder))
    except OSError:
        return []


def same_entry(a, b):
    """Both paths name one entry of the disk; a link is itself, not what it points to."""
    try:
        return os.path.samestat(os.lstat(a), os.lstat(b))
    except OSError:
        return False


def fold(text):
    """`text` without what a disk may ignore in a name: the letters' case and the way accents are encoded."""
    return unicodedata.normalize("NFD", unicodedata.normalize("NFD", text).casefold())


def spelled(path, listings=None):
    """The absolute `path` with every part as its folder lists it: macOS also finds a folder under another case or
    accent encoding, but every comparison here is by text. Parts that are not there stay as given; no link is
    followed. `listings` keeps what was read, for many calls in a row."""
    listings = {} if listings is None else listings
    parent, name = os.path.split(path)
    if parent == path or not name:
        return path
    parent = spelled(parent, listings)
    if parent not in listings:
        listings[parent] = listdir(parent)
    here = os.path.join(parent, name)
    if name in listings[parent] or not os.path.lexists(here):
        return here
    return next((p for p in (os.path.join(parent, n) for n in listings[parent]) if same_entry(p, here)), here)


def canonical(arg):
    """An absolute path with its parents' links resolved and in the disk's spelling; the last part is as given."""
    parent, name = os.path.split(os.path.abspath(expanduser(arg)))
    return os.path.join(spelled(os.path.realpath(parent)), name)


def real_dir(path):
    return os.path.isdir(path) and not is_link(path)


def same_file(a, b):
    try:
        return os.path.samefile(a, b)
    except OSError:
        return False


def crosses(path, link):
    """Resolving `path` goes through `link`, so it ends when the link goes. `realpath` does not tell the way."""
    here, todo, followed = os.sep, path.split(os.sep)[::-1], 0
    while todo:
        part = todo.pop()
        if part in ("", os.curdir):
            continue
        if part == os.pardir:
            here = os.path.dirname(here)
            continue
        here = os.path.join(here, part)
        if here == link or same_entry(here, link):
            return True
        if os.path.islink(here):
            followed += 1
            if followed > 40:                       # a loop
                return False
            target = os.readlink(here)
            todo.extend(target.split(os.sep)[::-1])
            here = os.sep if os.path.isabs(target) else os.path.dirname(here)
    return False


@contextlib.contextmanager
def clean_git_env():
    """Git's own variables would point every git call here at another repository."""
    saved = {k: os.environ.pop(k) for k in list(os.environ) if k.startswith("GIT_")}
    os.environ["GIT_OPTIONAL_LOCKS"] = "0"      # a read must not write an index
    try:
        yield
    finally:
        del os.environ["GIT_OPTIONAL_LOCKS"]
        os.environ.update(saved)


def git_output(repo, *args):
    """stdout of one git call, or None when it fails."""
    try:
        res = subprocess.run(["git", "-C", repo] + list(args), stdout=subprocess.PIPE, stderr=subprocess.DEVNULL,
                             timeout=GIT_TIMEOUT, encoding="utf-8", errors="surrogateescape")
    except (OSError, subprocess.SubprocessError):
        return None
    return res.stdout if res.returncode == 0 else None


# -- replacing text -------------------------------------------------------------------------------

JSON_CHAR_RE = re.compile(r"\\u([0-9a-fA-F]{4})")
JSON_CHAR_BEFORE_RE = re.compile(r"(?<!\\)(?:\\\\)*\\u([0-9a-fA-F]{4})$")


def real_end(text, at, is_json=False):
    """A name ends at `at`: not a letter, digit, `_` or `-` next, nor a dot followed by one of these."""
    if at >= len(text):
        return True
    ch = text[at]
    if is_json and ch == "\\":
        escape = JSON_CHAR_RE.match(text, at)
        ch = chr(int(escape.group(1), 16)) if escape else ch
    if ch.isalnum() or ch in "_-":
        return False
    if ch == "." and at + 1 < len(text):
        after = text[at + 1]
        return not (after.isalnum() or after in "_-")
    return True


BEHIND_RE = re.compile(r"(?:^|[^\w\-]|\\[nrtbf])(?:tasks|orchestrations|map)/$")


class Rule(object):
    """One replacement. `kind`: `path` (any left neighbour), `id` (a task or lesson id, not in the middle of a longer
    name or path), `entry` (only behind tasks/, orchestrations/ or map/). `siblings`: longer strings that are another
    name and keep their text. `plain`: the new text without JSON escapes, when `new` has them."""

    def __init__(self, new, kind, siblings=(), plain=None):
        self.new, self.kind, self.siblings = new, kind, tuple(siblings)
        self.json = [json.dumps(new if plain is None else plain, ensure_ascii=a)[1:-1] for a in (False, True)]


def _trie(words):
    """A regex that finds any of `words`, the longest first."""
    tree = {}
    for word in words:
        node = tree
        for ch in word:
            node = node.setdefault(ch, {})
        node[""] = True

    def emit(node):
        prefix = []
        while len(node) == 1 and "" not in node:
            ch, node = next(iter(node.items()))
            prefix.append(re.escape(ch))
        alts = [re.escape(ch) + emit(child) for ch, child in sorted(node.items()) if ch]
        if not alts:
            return "".join(prefix)
        body = alts[0] if len(alts) == 1 else "(?:%s)" % "|".join(alts)
        if "" in node:
            body = "(?:%s)?" % body
        return "".join(prefix) + body

    return emit(tree)


class Replacer(object):
    """All pairs at once, longest first. A match inside a new text that is already there is left, so a second run (and
    a new name that holds the old one) changes nothing twice."""

    def __init__(self, rules):
        self.rules = {old: rule for old, rule in rules.items() if old != rule.new}
        self.lengths = sorted(set(map(len, self.rules)), reverse=True)
        self.pattern = re.compile(_trie(self.rules)) if self.rules else None
        news = sorted(set(text for rule in self.rules.values() for text in [rule.new] + rule.json))
        self.done = {}
        for old, rule in self.rules.items():
            hits = []
            for new in news:
                at = new.find(old)
                while at >= 0:
                    if new != old:
                        hits.append((at, new))
                    at = new.find(old, at + 1)
            self.done[old] = hits

    def _fits(self, text, start, old, is_json):
        rule, end = self.rules[old], start + len(old)
        if not real_end(text, end, is_json):
            return False
        if any(text.startswith(s, start) and real_end(text, start + len(s), is_json) for s in rule.siblings):
            return False
        for at, new in self.done[old]:
            if start >= at and text.startswith(new, start - at) and real_end(text, start - at + len(new), is_json):
                return False
        if rule.kind == "path":
            return True
        behind = BEHIND_RE.search(text[max(0, start - 20):start])
        if rule.kind == "entry" or behind:
            return bool(behind)
        if start == 0:
            return True
        ch = text[start - 1]
        escape = JSON_CHAR_BEFORE_RE.search(text[max(0, start - 20):start]) if is_json else None
        if escape:
            ch = chr(int(escape.group(1), 16))
        if ch.isalnum() or ch in "_./~-":
            return is_json and ch in "nrtbf" and text[start - 2:start - 1] == "\\"     # `\n` in a JSON string
        return True

    def replace(self, text, is_json=False, ascii_json=False):
        """(new text, number of replacements). In JSON the new text is escaped as its writer does it."""
        if self.pattern is None:
            return text, 0
        out, last, pos, count = [], 0, 0, 0
        while True:
            match = self.pattern.search(text, pos)
            if match is None:
                break
            start = match.start()
            for length in self.lengths:
                old = text[start:start + length]
                if old in self.rules and self._fits(text, start, old, is_json):
                    out.append(text[last:start])
                    out.append(self.rules[old].json[ascii_json] if is_json else self.rules[old].new)
                    last = pos = start + length
                    count += 1
                    break
            else:
                pos = start + 1
        out.append(text[last:])
        return "".join(out), count


def escaped(text):
    """The spellings `text` has inside a JSON string, when they differ from it."""
    out = []
    for ascii_only in (True, False):
        form = json.dumps(text, ensure_ascii=ascii_only)[1:-1]
        if form != text and form not in out:
            out.append(form)
    return out


def homes():
    home = user_home()
    return list(dict.fromkeys([home, os.path.realpath(home)]))


def spellings(old, new):
    """[(old spelling, new spelling, new)]: as it is, and as JSON writes it when that differs."""
    out = [(old, new, new)]
    for ascii_only in (True, False):
        form = json.dumps(old, ensure_ascii=ascii_only)[1:-1]
        if form not in [o for o, _, _ in out]:
            out.append((form, json.dumps(new, ensure_ascii=ascii_only)[1:-1], new))
    return out


def path_forms(old, new):
    """The spellings of a path: absolute and `~/`, each also as JSON writes it."""
    forms = [(old, new)]
    for home in homes():
        if home != os.sep and under(old, home):
            new_form = "~" + new[len(home):] if under(new, home) else new
            forms.append(("~" + old[len(home):], new_form))
    return [form for pair in forms for form in spellings(*pair)]


def add_path(rules, old, new, parent=None):
    """The rules for one moved path. Names in its parent folder that start with its last part are other things."""
    if old == new:
        return
    name = os.path.basename(old)
    siblings = [n for n in listdir(parent or os.path.dirname(old)) if n != name and n.startswith(name)]
    if os.path.dirname(new) == os.path.dirname(old) and os.path.basename(new).startswith(name):
        siblings.append(os.path.basename(new))
    others = [os.path.join(os.path.dirname(old), n) for n in siblings]
    known = [form for other in others for form, _, _ in path_forms(other, other)]
    for old_form, new_form, plain in path_forms(old, new):
        rules[old_form] = Rule(new_form, "path", known, plain)


def add_id(rules, old, new, kind, longer=()):
    known = [form for other in longer for form, _, _ in spellings(other, other)]
    for old_form, new_form, plain in spellings(old, new):
        rules[old_form] = Rule(new_form, kind, known, plain)


# -- what there is --------------------------------------------------------------------------------

def records():
    """The rename.json files of earlier runs, oldest first."""
    out = []
    for path in sorted(glob.glob(os.path.join(glob.escape(backups_dir()), "rename-*", "rename.json"))):
        try:
            with open(path, encoding="utf-8") as fh:
                data = json.load(fh)
        except (OSError, ValueError):
            continue
        if isinstance(data, dict) and data.get("v") == 1 and isinstance(data.get("old"), str):
            data["moves"] = [m for m in data.get("moves") or [] if isinstance(m, dict)]
            data["links"] = [m for m in data.get("links") or [] if isinstance(m, dict)]
            out.append(data)
    return out


def linked_gitdir(folder):
    """The git dir a `.git` file in `folder` names, or None."""
    try:
        with open(os.path.join(folder, ".git"), encoding="utf-8", errors="surrogateescape") as fh:
            text = fh.read(4096)
    except OSError:
        return None
    if not text.startswith("gitdir:"):
        return None
    return os.path.normpath(os.path.join(folder, text[len("gitdir:"):].strip()))


def find_repos(disk):
    """(repositories, linked worktrees as (folder, git dir)) at `disk` and up to REPO_DEPTH levels below it."""
    repos, linked = [], []
    stack = [(disk, 0)]
    while stack:
        folder, depth = stack.pop()
        dotgit = os.path.join(folder, ".git")
        if os.path.isdir(dotgit):
            repos.append(folder)
        elif os.path.isfile(dotgit):
            gitdir = linked_gitdir(folder)
            if gitdir is not None and os.path.basename(os.path.dirname(gitdir)) == "worktrees":
                linked.append((folder, gitdir))
            elif gitdir is not None and os.sep + "modules" + os.sep not in gitdir:
                repos.append(folder)
        if depth < REPO_DEPTH:
            for name in listdir(folder):
                child = os.path.join(folder, name)
                if name not in SKIP_DIRS and real_dir(child):
                    stack.append((child, depth + 1))
    return sorted(repos), sorted(linked)


def common_git_dir(repo):
    dotgit = os.path.join(repo, ".git")
    return dotgit if os.path.isdir(dotgit) else linked_gitdir(repo)


def recorded_dotgit(gitdir):
    """The `.git` file of the worktree that `gitdir` (`<repository>/worktrees/<id>`) records, as git wrote it, or ""."""
    return (read_bytes(os.path.join(gitdir, "gitdir")) or b"").decode("utf-8", "surrogateescape").strip()


def status_field(text, name):
    m = re.search(r"^- %s:[ \t]*(.*)$" % name, text, re.M)
    return re.sub(r"\s*\(.*$", "", m.group(1).strip()) if m else ""


def read_text(path):
    try:
        with open(path, encoding="utf-8", errors="replace") as fh:
            return fh.read()
    except OSError:
        return ""


def read_bytes(path):
    try:
        with open(path, "rb") as fh:
            return fh.read()
    except OSError:
        return None


class FolderMove(object):
    """A task folder of the project. `merge`: the new one is there already and is the same project. `done`: moved."""

    def __init__(self, old_name, new_name, root, merge=False, done=False):
        self.old_name, self.new_name, self.root = old_name, new_name, root
        self.merge, self.done = merge, done
        self.old_dir, self.new_dir = (os.path.join(root, old_name), os.path.join(root, new_name))

    def existing(self):
        return [d for d in (self.old_dir, self.new_dir) if real_dir(d)]


class Survey(object):
    def __init__(self, old, new, typed=None):
        self.old, self.new = old, new
        self.typed = typed or old   # OLD before the disk's spelling replaced it
        self.listings = {}          # for spelled()
        self.old_name, self.new_name = os.path.basename(old), os.path.basename(new)
        self.disk = None            # where the folder stands now
        self.by_hand = self.undo = False
        self.refusals, self.notes, self.yours = [], [], []
        self.repos, self.roots, self.all_roots = [], [], []
        self.worktrees = []         # dicts: old (path before), new, disk, inside, repo, linked,
                                    # missing (why it is skipped), lost
        self.tasks = []             # FolderMove
        self.docs = None            # (old entry, new entry, done)
        self.docs_entries = []      # entries whose texts are searched
        self.chats = []             # (old folder, new folder, merge, link_stays)
        self.done_chats = []        # (old folder, new folder) already moved
        self.left_chats = []        # (folder, why)
        self.home_links = []        # (link, old target, new target)
        self.checkins = []          # (old file, new file)
        self.keep_links = []        # (path, target, session ids)
        self.live = []              # sessionfacts entries that sit in the project
        self.files = dict((key, []) for key, _ in STORES)     # store -> [paths]
        self.lines = []             # (path, number, before, after), only when asked
        self.held_new = 0           # files that already named the new path or id
        self.escaped_old = False    # a file writes the old name's letters as \\uXXXX, which the undo does not
        self.records = []
        self.agent_links = []       # (.agent link, its target, the new target)
        self.agent_led = set()      # the .agent links, where they stand after the run, that lead somewhere before it
        self.live_ids = frozenset() # every live session, also those elsewhere
        self.live_only = set()      # session records whose only old text a live session writes again
        self.rules = {}             # what the texts are changed with, built before anything moves
        self.problems = []          # what a run could not do

    def refuse(self, text):
        if text not in self.refusals:
            self.refusals.append(text)

    def place(self, path):
        """A path that a record, git or Claude wrote, spelled as OLD and NEW are here. Of a folder that is gone (or a
        link), only the spelling given for OLD or NEW is known."""
        if not os.path.isabs(path):
            return path
        path = spelled(os.path.normpath(path), self.listings)
        for root in (self.old, self.new):
            head = first_parts(path, root)
            if head != root and fold(head) == fold(root) and not real_dir(root) and not real_dir(head):
                return root + path[len(head):]
        return path

    def recorded(self, back=True):
        """The earlier runs between these two folders; `back`: those of the other direction too."""
        ways = [(self.old, self.new)] + ([(self.new, self.old)] if back else [])
        return [r for r in self.records if (r["old"], r.get("new")) in ways]

    @property
    def unfinished(self):
        mine = self.recorded(back=False)
        return bool(mine) and not mine[-1].get("finished")

    @property
    def stopped(self):
        """The last run between these two folders, in either direction, did not finish. A finished one says nothing
        about a folder that stands at OLD: a newer project may have come there since."""
        runs = self.recorded()
        return bool(runs) and not runs[-1].get("finished")

    def missing_links(self):
        return [k for k in self.keep_links if not os.path.lexists(k[0])]

    def at(self, path):
        """Where `path` is once the folder has moved."""
        return swap(path, self.old, self.new)

    def places(self, path):
        """`path` as it is, and where it was before and is after the move."""
        return list(dict.fromkeys((path, swap(path, self.new, self.old), swap(path, self.old, self.new))))

    def moved_places(self):
        """[(old, new)] of the project folder, its docs entry and its task folders, under every name their roots have."""
        out = [(self.old, self.new)]
        if self.docs:
            for root in dict.fromkeys((docs_store(), os.path.realpath(docs_store()))):
                out.append(tuple(os.path.join(root, os.path.basename(p)) for p in self.docs[:2]))
        moved = [m for m in self.tasks if m.old_name != m.new_name]
        for root in tasks_root_names() if moved else ():
            out += [(os.path.join(root, m.old_name), os.path.join(root, m.new_name)) for m in moved]
        return out

    @property
    def merged(self):
        return any(m.merge for m in self.tasks)

    def moves(self):
        """What rename.json lists."""
        out = []
        if not self.by_hand and self.disk == self.old:
            out.append(("folder", self.old, self.new))
        out.extend(("tasks", m.old_dir, m.new_dir) for m in self.tasks if not m.done and m.old_name != m.new_name)
        if self.docs and not self.docs[2]:
            out.append(("docs", self.docs[0], self.docs[1]))
        out.extend(("claude", a, b) for a, b, _, _ in self.chats)
        out.extend(("checkin", a, b) for a, b in self.checkins)
        return [{"kind": k, "from": a, "to": b} for k, a, b in out]

    def broken_worktrees(self):
        """Worktrees git cannot reach once the folder stands at NEW, or only through a link at OLD, which goes one day
        (git writes both ways down, each absolute or relative)."""
        out = []
        for wt in self.worktrees:
            if wt["missing"]:
                continue
            gitdir = linked_gitdir(wt["disk"])
            if gitdir is None or not os.path.isdir(gitdir):
                out.append(wt)
                continue
            back = os.path.join(gitdir, recorded_dotgit(gitdir))
            if (not same_file(back, os.path.join(wt["disk"], ".git")) or crosses(gitdir, self.old)
                    or crosses(back, self.old)):
                out.append(wt)
        return out

    def left_to_do(self):
        moving = self.by_hand is False and self.disk == self.old
        return bool(moving or any(not m.done and m.old_name != m.new_name for m in self.tasks)
                    or (self.docs and not self.docs[2]) or self.chats or self.home_links or self.checkins
                    or self.agent_links or (self.by_hand and (self.broken_worktrees() or self.missing_links()))
                    or any(p not in self.live_only for paths in self.files.values() for p in paths)
                    or self.unfinished)


# -- the disk state -------------------------------------------------------------------------------

def state_of(path, other):
    """absent | real | link_to_other | link | file."""
    if not os.path.lexists(path):
        return "absent"
    if is_link(path):
        return "link_to_other" if os.path.realpath(path) == os.path.realpath(other) else "link"
    return "real" if os.path.isdir(path) else "file"


def check_paths(s):
    """Refusals about OLD and NEW themselves; sets disk, by_hand and undo."""
    old, new = s.old, s.new
    if not s.old_name or not s.new_name:
        s.refuse("The root folder cannot be renamed.")
        return
    if old == new:
        if s.typed != old:
            s.refuse("%s is already called %s. %s" % (tilde(s.typed), s.old_name, third_name(s, s.typed)))
        else:
            s.refuse("The old and the new folder are the same.")
        return
    case_only = fold(old) == fold(new)
    if case_only:
        s.refuse("Only the case or the accent encoding of the name differs; rename twice, through another name.")
    elif under(new, old) or under(old, new):
        s.refuse("One of the folders lies inside the other.")
    old_state, new_state = state_of(old, new), state_of(new, old)
    recorded_link = any(k.get("path") == new and k.get("target") == old for r in s.records for k in r["links"])
    if old_state == "real" and new_state == "absent":
        s.disk = old
    elif old_state == "real" and new_state == "link_to_other" and recorded_link:
        s.disk, s.undo = old, True
    elif old_state in ("absent", "link_to_other") and new_state == "real":
        s.disk, s.by_hand = new, True
    else:
        if old_state == "real":
            s.disk = old
        if old_state == "file":
            s.refuse("%s is a file, not a folder." % tilde(old))
        elif old_state == "link":
            s.refuse("%s is a link to %s, not to the new folder." % (tilde(old), tilde(os.path.realpath(old))))
        elif old_state in ("absent", "link_to_other") and new_state != "real":
            s.refuse("There is no folder %s." % tilde(old))
        if new_state == "link_to_other" and old_state == "real":
            s.refuse("%s is a link to %s that no orch rename recorded; remove it first." % (tilde(new), tilde(old)))
        elif new_state != "absent" and old_state == "real" and not case_only:
            s.refuse("%s already exists." % tilde(new))
    parent = os.path.dirname(new)
    if not os.path.isdir(parent):
        s.refuse("The folder that would hold the new one does not exist: %s." % tilde(parent))
    elif s.disk == old and device(parent) != device(old):
        s.refuse("The new place is on another disk.")
    for name, root in (("orch's tasks", orch_root()), ("orch's docs store", docs_store()), ("orch's data", data_root()),
                       ("Claude's chat folders", os.path.join(claude_home(), "projects"))):
        inside = [p for p in (old, new) if under(spelled(os.path.realpath(p)), spelled(os.path.realpath(root)))
                  or under(p, spelled(os.path.realpath(root)))]
        if inside:
            s.refuse("%s lies in %s (%s); name the project folder itself, its records follow it."
                     % (tilde(inside[0]), name, tilde(root)))
            s.disk = None
            break
    if old == spelled(os.path.realpath(user_home())):
        s.refuse("%s is your home folder." % tilde(old))
        s.disk = None                                   # nothing in it is worth surveying
    for name, root in (("orch's data", data_root()), ("Claude's folder", claude_home()), ("orch's tasks", orch_root()),
                       ("orch's docs store", docs_store())):
        if under(spelled(os.path.realpath(root)), spelled(os.path.realpath(old))):
            s.refuse("%s holds %s (%s)." % (tilde(old), name, tilde(root)))
            s.disk = None
    if _reserved(s.new_name):
        s.refuse("The name %r is reserved by orch." % s.new_name)


def third_name(s, recorded):
    """How to go on when the folder's name was changed by hand to the same name in other letters."""
    return ("To change records that still say %s: move the folder to a third name by hand, then run orch rename %s "
            "THIRD, and from there to the name you want." % (tilde(recorded), quote(tilde(recorded))))


def check_spelling(s):
    """Refuse when the records know the folder only under another case or accent encoding: by text they would not
    match, and what they protect (a working agent) and hold (the tasks) would be missed."""
    exact, others, tasks = False, set(), []
    paths = [docs.entry_home(os.path.join(docs_store(), n)) for n in listdir(docs_store())]
    for name in listdir(orch_root()):
        folder = os.path.join(orch_root(), name)
        if name.startswith(".") or not real_dir(folder):
            continue
        paths += recorded_paths(folder)
        twin = os.path.join(orch_root(), s.old_name + name[len(s.old_name):])
        if folder != twin and same_entry(folder, twin) and read_repo_json(folder)[1] in s.roots:
            tasks.append(name)
    if s.by_hand:
        paths += [p for r in s.records for p in (r["old"], r.get("new")) if isinstance(p, str)]
    for path in paths:
        path = os.path.normpath(expanduser(path)) if path else ""
        if under(path, s.old):
            exact = True
        elif under(s.place(path), s.old):
            head = first_parts(path, s.old)
            if fold(head) == fold(s.old):
                others.add(head)
    if others and not exact:
        known = sorted(others)[0]
        if s.by_hand:
            s.refuse("The records spell the old folder %s; use that spelling." % tilde(known))
        else:
            s.refuse("The records spell this folder %s, the disk %s. %s" % (tilde(known), tilde(s.old),
                                                                             third_name(s, known)))
        return
    if others:
        s.notes.append("Some records spell the folder %s; the text of these stays as it is."
                       % ", ".join(map(tilde, sorted(others))))
    if tasks:
        s.refuse("The task folder is called %s, the project folder %s; move the task folder to that spelling first "
                 "(through a third name)." % (", ".join(tasks), s.old_name))


def device(path):
    return os.stat(path).st_dev


TAKEN = "another repository is in its folder now"


def worktree_state(s, folder, gitdir):
    """What stands at `folder`, where git records the worktree of `gitdir`: gone | bare (a folder without .git) | repo
    (with its own repository) | other (a worktree or submodule of another repository) | ours."""
    dotgit = os.path.join(folder, ".git")
    if not os.path.isdir(folder):
        return "gone"
    if not os.path.lexists(dotgit):
        return "bare"
    if os.path.isdir(dotgit):
        return "repo"
    named = linked_gitdir(folder)
    if named is None or not os.path.isdir(named) or s.place(named) in s.places(gitdir) or same_file(named, gitdir):
        return "ours"
    back = recorded_dotgit(named)
    return "other" if not back or same_file(os.path.join(named, back), dotgit) else "ours"


def survey_worktrees(s, repo):
    """The linked worktrees of `repo`, from git's own records. `git worktree list` reads a relative one only from where
    the repository stands now; one written before the folder moved by hand or in a stopped run leads elsewhere."""
    common = common_git_dir(repo)
    real_disk = os.path.realpath(s.disk)
    ran = any(m.get("kind") == "folder" for r in s.recorded() for m in r["moves"])
    out = []
    for name in listdir(os.path.join(common, "worktrees")) if common else ():
        gitdir = os.path.join(common, "worktrees", name)
        text = recorded_dotgit(gitdir)
        if not text:
            continue
        read = [os.path.dirname(os.path.normpath(os.path.join(place, text))) for place in s.places(gitdir)]
        found = next((p for p in read if s.place(linked_gitdir(p) or "") in s.places(gitdir)), None)
        path = s.place(found or read[-1 if s.by_hand or s.stopped else 0])      # else as it was when git wrote it
        rel_from = next((p for p in (s.old, s.new, s.disk, real_disk) if under(path, p)), None)
        if rel_from is None:
            wt = {"old": path, "new": path, "disk": path, "inside": False}
        else:
            wt = {"old": swap(path, rel_from, s.old), "new": swap(path, rel_from, s.new),
                  "disk": swap(path, rel_from, s.disk), "inside": True}
        state = worktree_state(s, wt["disk"], gitdir)
        # who moved the folder by hand may have moved it more than once, and then neither place tells
        wt["lost"] = not (found or os.path.isabs(text) or ran or not s.by_hand)
        wt["repo"], wt["linked"] = repo, state in ("ours", "bare")      # linked: an .agent link there is the project's
        wt["missing"] = (
            "git records it as %s, which leads to it neither from the old nor from the new place" % os.path.dirname(text)
            if wt["lost"] else
            {"gone": "its folder is already gone", "repo": TAKEN,
             "bare": "its folder has no .git file (`git worktree prune` in the project takes it off git's list; if you "
                     "leave it there, git may write that file again)"}.get(state))
        # `git worktree repair` looks at every worktree on the list and takes over what it finds in their folders
        later = os.path.dirname(os.path.normpath(os.path.join(s.at(gitdir), text)))
        strange = [wt["disk"]] if state == "other" else []
        if wt["missing"] and not wt["inside"] and os.path.isdir(later) and not same_file(later, wt["disk"]):
            strange.append(later)
        for folder in strange:
            s.refuse("Git still lists %s as a worktree of this project, but something else is there now, which git's "
                     "repair would take over. Remove %s first, if that worktree is not needed any more."
                     % (tilde(folder), tilde(gitdir)))
        out.append(wt)
    return sorted(out, key=lambda wt: wt["old"])


def survey_repos(s):
    """Repositories, their worktrees, their roots, and locks."""
    repos, linked = find_repos(s.disk)
    real_disk = os.path.realpath(s.disk)
    for folder, gitdir in linked:
        common = os.path.dirname(os.path.dirname(gitdir))
        if s.by_hand:
            common = swap(s.place(common), s.old, s.new)
        elif s.recorded():                      # the undo of a run that stopped before it repaired the worktrees
            common = swap(common, s.new, s.old)
        if folder == s.disk:
            s.refuse("%s is a linked worktree; rename its repository instead." % tilde(s.old))
        elif not under(s.place(os.path.realpath(common)), real_disk):
            s.refuse("%s holds a worktree of a repository outside it: %s."
                     % (tilde(s.old), tilde(swap(folder, s.disk, s.old))))
    s.repos = repos
    for repo in repos:
        roots = root_commits(repo)
        s.all_roots.extend(roots)
        if repo == s.disk:
            s.roots = roots
        s.worktrees += survey_worktrees(s, repo)
        common = common_git_dir(repo)
        if common:
            locks = [os.path.join(common, "index.lock")]
            locks += glob.glob(os.path.join(glob.escape(common), "worktrees", "*", "index.lock"))
            for lock in locks:
                if os.path.lexists(lock):
                    s.refuse("Git is busy or crashed here: %s exists." % tilde(lock))


# -- task folders ---------------------------------------------------------------------------------

def task_dirs(folder):
    return [os.path.join(folder, n) for n in listdir(folder)
            if not n.startswith(".") and n != "lessons" and real_dir(os.path.join(folder, n))]


def recorded_paths(folder):
    """The `repo:` paths the tasks of `folder` record."""
    out = []
    for task in task_dirs(folder):
        repo = status_repo_path(os.path.join(task, "status.md"))
        if repo:
            out.append(os.path.normpath(expanduser(repo)))
    return out


def records_path(s, folder, *wanted):
    return any(s.place(p) == w or os.path.realpath(p) == os.path.realpath(w) for p in recorded_paths(folder)
               for w in wanted)


def is_folder_of(name, base):
    return name == base or re.fullmatch(re.escape(base) + "-[0-9a-f]{4}", name) is not None


def clashes(src, dst):
    """Names both folders hold, other than generated files."""
    out = []
    for name in listdir(src):
        if name in GENERATED or not os.path.lexists(os.path.join(dst, name)):
            continue
        a, b = os.path.join(src, name), os.path.join(dst, name)
        if name == "lessons" and real_dir(a) and real_dir(b):
            out.extend("lessons/" + n for n in listdir(a) if os.path.lexists(os.path.join(b, n)) and n != ".DS_Store")
        else:
            out.append(name)
    return out


def survey_tasks(s):
    """The task folders that belong to the project, and where each goes."""
    root = orch_root()
    base, new_base = s.old_name, s.new_name
    recorded = {}       # where a folder belongs after the rename -> its place before, from earlier runs in both ways
    for r in s.recorded():
        forth = r["old"] == s.old
        for m in r["moves"]:
            if m.get("kind") == "tasks" and isinstance(m.get("from"), str) and isinstance(m.get("to"), str):
                a, b = (m["from"], m["to"]) if forth else (m["to"], m["from"])
                recorded[b] = a
    targets = dict((a, os.path.basename(b)) for b, a in recorded.items())
    names = [n for n in listdir(root) if not n.startswith(".") and n != "lessons" and real_dir(os.path.join(root, n))]

    def recorded_root(name):
        state, commit = read_repo_json(os.path.join(root, name))
        if state == "bad":
            s.notes.append("Unreadable %s in %s." % (REPO_JSON, tilde(os.path.join(root, name))))
        return commit

    def ours(name, commit):
        return commit in s.roots or records_path(s, os.path.join(root, name), s.old, s.new)

    taken = set()
    for name in sorted(names, key=lambda n: os.path.join(root, n) not in targets):     # what an earlier run moved first
        if not is_folder_of(name, base):
            continue
        commit = recorded_root(name)
        known = targets.get(os.path.join(root, name))
        emptied = known and commit is None and all(n in GENERATED for n in listdir(os.path.join(root, name)))
        if not (ours(name, commit) or emptied):
            continue
        if base == new_base:
            s.tasks.append(FolderMove(name, name, root))
            continue
        suffix = name[len(base):]
        first = commit or (s.roots[0] if s.roots else None)
        options = [new_base + suffix]
        if not suffix and first:
            options.append("%s-%s" % (new_base, first[:4]))
        if known:
            options = [known] + [o for o in options if o != known]
        target = merge = None
        for option in options:
            folder = os.path.join(root, option)
            if os.path.lexists(folder) and real_dir(folder):
                state, other = read_repo_json(folder)
                if (state == "ok" and (other == commit or other in s.roots)) or (emptied and option == known):
                    target, merge = option, True
                    break
        if target is None:
            target = next((o for o in options if not os.path.lexists(os.path.join(root, o)) and not _reserved(o)
                           and o not in taken), None)
        if target is None or target in taken:
            s.refuse("The new name is taken by another project's task folder: %s." % ", ".join(options))
            continue
        taken.add(target)
        if merge:
            both = clashes(os.path.join(root, name), os.path.join(root, target))
            if both:
                s.refuse("Task folders %s and %s both hold: %s." % (name, target, ", ".join(both)))
        s.tasks.append(FolderMove(name, target, root, merge=bool(merge)))

    if base == new_base:
        return
    refuse_other_checkouts(s)
    handled = set(m.new_name for m in s.tasks)
    for name in names:
        if name in handled or not is_folder_of(name, new_base):
            continue
        commit = recorded_root(name)
        before = recorded.get(os.path.join(root, name))
        old_name = os.path.basename(before) if before else base + name[len(new_base):]
        if os.path.lexists(os.path.join(root, old_name)):
            continue
        if ((before and (ours(name, commit) or not task_dirs(os.path.join(root, name))))
                or (s.by_hand and commit in s.roots and records_path(s, os.path.join(root, name), s.old))):
            s.tasks.append(FolderMove(old_name, name, root, done=True))
    if not s.tasks:
        note_unnamed_folder(s, names)


def git_dir_of(folder):
    """The shared git dir of the checkout `folder` lies in, or None."""
    common = git_output(folder, "rev-parse", "--git-common-dir")
    return os.path.realpath(os.path.join(folder, common.rstrip("\n"))) if common else None


def other_checkout(s, path):
    """The main folder of the repository at `path` when that is another one than this project's, else None (also when
    nothing is there any more). A worktree of this project is no other repository."""
    if not os.path.isabs(path) or not os.path.isdir(path):
        return None
    theirs, mine = git_dir_of(path), git_dir_of(s.disk)
    if theirs is None or mine is None or same_file(theirs, mine):
        return None
    return os.path.dirname(theirs) if os.path.basename(theirs) == ".git" else os.path.realpath(path)


def refuse_other_checkouts(s):
    """Two clones with one folder name share a task folder: orch finds it by name and first commit. Renaming one must
    not take the other one's tasks along."""
    wanted = (fold(s.old_name), fold(s.new_name))
    for m in s.tasks:
        for folder in m.existing():
            for path in dict.fromkeys(recorded_paths(folder)):
                other = other_checkout(s, path)
                if other and fold(os.path.basename(other)) in wanted and set(root_commits(other)) & set(s.roots):
                    s.refuse("Task folder %s also holds tasks of another clone of this project, %s, which would no "
                             "longer find them." % (os.path.basename(folder), tilde(other)))


def note_unnamed_folder(s, names):
    """No task folder has the project's name: say so when one with its history does not belong to another checkout."""
    for name in names:
        folder = os.path.join(orch_root(), name)
        if s.roots and read_repo_json(folder)[1] in s.roots:
            paths = recorded_paths(folder)
            if paths and not any(other_checkout(s, p) for p in paths):
                s.notes.append("No task folder is called %s, but %s holds tasks of a project with the same history. It "
                               "keeps its name; if it is this project's, orch will not find it by the new name."
                               % (s.old_name, name))


def project_tasks(s):
    """(label, folder) of every task and milestone folder of the project."""
    out = []
    owned = set(d for m in s.tasks for d in m.existing())
    for name in listdir(orch_root()):
        folder = os.path.join(orch_root(), name)
        if name.startswith(".") or name == "lessons" or not real_dir(folder):
            continue
        for task in task_dirs(folder):
            text = read_text(os.path.join(task, "status.md"))
            if not text:
                continue
            here = folder in owned
            for field in ("repo", "worktree"):
                path = expanduser(status_field(text, field))
                if os.path.isabs(path) and any(under(s.place(p), root) for p in (path, os.path.realpath(path))
                                               for root in (s.old, s.new)):
                    here = True
            if here:
                out.append(("%s/%s" % (name, os.path.basename(task)), task))
                for inner in listdir(task):
                    sub = os.path.join(task, inner)
                    if inner.startswith("m") and os.path.isfile(os.path.join(sub, "status.md")):
                        out.append(("%s/%s/%s" % (name, os.path.basename(task), inner), sub))
    return out


def check_same_project(s):
    """By hand: the folder at NEW must be the one that stood at OLD."""
    if s.recorded():
        return
    for name in listdir(orch_root()):
        folder = os.path.join(orch_root(), name)
        if not real_dir(folder):
            continue
        state, commit = read_repo_json(folder)
        if state != "ok" or commit not in s.all_roots:
            continue
        if is_folder_of(name, s.old_name) or is_folder_of(name, s.new_name):
            return
        if any(under(s.place(p), s.old) or under(s.place(p), s.new) for p in recorded_paths(folder)):
            return
    link = os.path.join(s.new, ".agent")
    if is_link(link) and os.path.basename(readlink(link).rstrip("/\\")) == s.old_name:
        return
    s.refuse("%s exists, but nothing shows it is the project that stood at %s." % (tilde(s.new), tilde(s.old)))


# -- docs, chats, links ---------------------------------------------------------------------------

def docs_move_recorded(s, old_entry, new_entry):
    """An earlier run between these two folders moved this docs entry, in either direction."""
    return any(m.get("kind") == "docs" and {m.get("from"), m.get("to")} == {old_entry, new_entry}
               for r in s.recorded() for m in r["moves"])


def moved_target(s, target, moved):
    """Where the absolute `target` of a link is once the folders `moved`, [(old, new)], have moved; None: not in them."""
    target = os.path.normpath(target)
    parent, leaf = os.path.split(target)
    for form in (s.place(target), s.place(os.path.join(os.path.realpath(parent), leaf))):
        for old, new in moved:
            if under(form, old):
                return swap(form, old, new)
    return None


def led_to(s, base, target):
    """(the absolute path that a link in the folder `base` names, whether something is there). A relative target is
    read from where `base` stands now, then from its place before and after the move: a move by hand and a run that
    stopped leave the text made for the other place. A docs entry is there under its old or its new name, what lies
    in the project folder at its old or its new place, and an .agent link when it leads somewhere itself."""
    def there(path):
        after = moved_target(s, path, s.moved_places()) or path
        if after in s.agent_led or os.path.exists(after):
            return True
        folder, name = os.path.split(path)
        both = name in (s.old_name, s.new_name) and os.path.realpath(folder) == os.path.realpath(docs_store())
        return any(os.path.exists(os.path.join(folder, n)) for n in ((s.old_name, s.new_name) if both else (name,)))

    paths = [os.path.normpath(os.path.join(place, target)) for place in s.places(base)]
    return next(((path, True) for path in paths if there(path)), (paths[0], False))


def survey_agent_links(s):
    """The .agent links whose text must change to lead where they led: the docs entry or the project folder on the way
    moves, or a relative link itself stands elsewhere afterwards."""
    store = os.path.realpath(docs_store())
    for base in s.repos + [w["disk"] for w in s.worktrees if w["linked"]]:
        link = os.path.join(base, ".agent")
        if not is_link(link):
            continue
        target = text = readlink(link)
        full, works = led_to(s, base, target)
        if works:
            s.agent_led.add(s.at(link))
        elif not os.path.isabs(target):
            continue
        folder, name = os.path.split(full)
        if s.docs and name == s.old_name and os.path.realpath(folder) == store:
            there = os.path.join(folder, s.new_name)
            text = os.path.join(os.path.dirname(target.rstrip("/\\")), s.new_name)
        else:
            there = moved_target(s, full, s.moved_places()) or full
        if os.path.normpath(os.path.join(s.at(base), text)) != there:
            text = there if os.path.isabs(target) else os.path.relpath(there, s.at(base))
        if text != target:
            s.agent_links.append((link, target, text))


def survey_docs(s):
    store = docs_store()
    entries = []
    for repo in s.repos:
        try:
            name, how = docs.resolve_entry(repo, store)
        except (OrchError, OSError) as exc:
            s.refuse("The docs entry of %s cannot be told: %s" % (tilde(repo), exc))
            continue
        if repo != s.disk:
            if how not in ("new", "foreign"):
                entries.append(os.path.join(store, name))
            continue
        old_entry, new_entry = os.path.join(store, s.old_name), os.path.join(store, s.new_name)
        if s.by_hand and how in ("new", "name") and s.old_name != name:
            if os.path.realpath(expanduser(docs.entry_home(old_entry) or os.sep)) == os.path.realpath(s.old):
                name, how = s.old_name, "home"
        if s.old_name != s.new_name:
            ours_already = ((s.by_hand or s.stopped or (how == "link" and s.recorded()))
                            and not os.path.isdir(old_entry) and name in (s.old_name, s.new_name))
            if (name == s.new_name and not os.path.lexists(new_entry) and real_dir(old_entry)
                    and docs_move_recorded(s, old_entry, new_entry)):
                s.docs = (old_entry, new_entry, False)      # undoing a run that stopped before it changed the link
                entries.append(old_entry)
                continue
            if ours_already and os.path.isdir(new_entry):
                s.docs = (old_entry, new_entry, True)
                entries.append(new_entry)
                continue
            if os.path.lexists(new_entry):
                s.refuse("The docs store already has an entry named %s." % s.new_name)
            elif name == s.old_name and how not in ("new", "foreign") and os.path.isdir(old_entry):
                s.docs = (old_entry, new_entry, False)
                other = other_checkout(s, expanduser(docs.entry_home(old_entry)))
                if other:
                    s.refuse("Docs entry %s belongs to another checkout, %s." % (name, tilde(other)))
        if how not in ("new", "foreign"):
            entries.append(os.path.join(store, name))
    s.docs_entries = [e for e in dict.fromkeys(entries) if real_dir(e)]
    survey_agent_links(s)


def chat_home(s, folder_name, cwds):
    """The one of `cwds`, the places its first chat's folder has had, that a Claude data folder is named after, itself
    or for a folder in it; the longest that fits. A folder that stands beside OLD counts too when its name fits
    better. None: no place fits."""
    def best(paths):
        return max((p for p in paths if (folder_name + "-").startswith(encode(p) + "-")), key=lambda p: len(encode(p)),
                   default=None)

    home = best(cwds)
    if home is not None and folder_name != encode(home):
        parent = os.path.dirname(s.old)
        home = best([home] + [os.path.join(parent, n) for n in listdir(parent)])
    return home


def movable(src, dst):
    """The entries of a Claude data folder that can go to `dst`: all, or those it lacks when it is there."""
    return [n for n in listdir(src) if is_link(dst) or not os.path.lexists(os.path.join(dst, n))]


def other_chats(s, folder):
    """Another folder that is still there and whose chats lie in this Claude data folder too (`a-b` and `a/b` get one
    name), or None."""
    for transcript in memory.transcripts(folder):
        cwd = memory.transcript_head(transcript)[0]
        if (cwd and encode(cwd) == os.path.basename(folder) and os.path.isdir(cwd)
                and not any(under(s.place(os.path.realpath(cwd)), root) for root in (s.old, s.new, s.disk))):
            return cwd
    return None


def survey_chats(s):
    projects = os.path.join(claude_home(), "projects")

    def moved_already(src, dst):
        if not (real_dir(src) and movable(src, dst)) and (src, dst) not in s.done_chats:
            s.done_chats.append((src, dst))

    for name in listdir(projects):
        folder = os.path.join(projects, name)
        if not real_dir(folder):
            continue
        cwd = memory.folder_project(folder)
        if cwd is None:
            if name != encode(s.old):
                continue
            cwd = s.old
        # a chat keeps the folder it started in, as it was typed then; earlier renames, which record the disk's
        # spelling, say where that is now
        cwds = [s.place(cwd), cwd]
        for r in s.records:
            if isinstance(r.get("new"), str):
                cwds += [swap(c, r["old"], r["new"]) for c in list(cwds) if under(c, r["old"])]
        cwds = list(dict.fromkeys(cwds))
        home = chat_home(s, name, cwds)
        if home is None:
            if under(s.place(cwd), s.old) or name == encode(s.old):
                s.left_chats.append((folder, "its name does not fit the folder it records"))
            continue
        rest = name[len(encode(home)):]
        if under(home, s.new):
            moved_already(os.path.join(projects, encode(swap(home, s.new, s.old)) + rest), folder)
            continue
        if not under(s.place(home), s.old):     # another project's, also of one that stood at OLD earlier
            if name == encode(s.old):
                s.left_chats.append((folder, "it also holds chats of %s" % tilde(home)))
            continue
        target = encode(swap(s.place(home), s.old, s.new)) + rest
        new_folder = os.path.join(projects, target)
        if target == name:
            continue
        if len(target) > ENCODED_LIMIT:
            s.left_chats.append((folder, "the new name is too long for this tool to make"))
        elif is_link(new_folder) and os.path.realpath(new_folder) != os.path.realpath(folder):
            s.left_chats.append((folder, "a link to something else has the new name"))
        elif real_dir(new_folder) and not movable(folder, new_folder):
            moved_already(folder, new_folder)
            if listdir(folder):
                s.left_chats.append((folder, "the new folder has entries of the same names"))
        else:
            theirs = other_chats(s, folder)
            if theirs:
                s.left_chats.append((folder, "it also holds chats of %s" % tilde(theirs)))
            else:
                s.chats.append((folder, new_folder, real_dir(new_folder), False))
    for r in s.recorded():
        for m in r["moves"]:
            if m.get("kind") == "claude" and isinstance(m.get("from"), str) and isinstance(m.get("to"), str):
                moved_already(*((m["from"], m["to"]) if r["old"] == s.old else (m["to"], m["from"])))


def survey_home_links(s):
    home = claude_home()
    moved = s.moved_places() + [(a, b) for a, b, merge, _ in s.chats if not merge]
    moved += [(a, b) for a, b in s.done_chats if not real_dir(a)]

    def look(path):
        try:
            target = readlink(path)
        except OSError:
            return
        base = os.path.realpath(os.path.dirname(path))
        there = moved_target(s, os.path.join(base, target), moved)
        if there:
            s.home_links.append((path, target, there if os.path.isabs(target) else os.path.relpath(there, base)))

    for name in listdir(home):
        if name in ("projects", "plugins", "orch-data"):
            continue
        path = os.path.join(home, name)
        if is_link(path):
            look(path)
        elif os.path.isdir(path):
            for inner in listdir(path):
                if is_link(os.path.join(path, inner)):
                    look(os.path.join(path, inner))


def survey_checkins(s):
    folder = usage.state_dir()
    for m in s.tasks:
        if m.old_name == m.new_name:
            continue
        prefix = "checkin-%s__" % m.old_name
        for name in listdir(folder):
            target = os.path.join(folder, "checkin-%s__%s" % (m.new_name, name[len(prefix):]))
            if name.startswith(prefix) and name.endswith(".json") and not os.path.lexists(target):
                s.checkins.append((os.path.join(folder, name), target))


# -- live sessions --------------------------------------------------------------------------------

def survey_sessions(s, keep_sessions):
    facts = sessionfacts.read()
    registry = glob.glob(os.path.join(glob.escape(os.path.join(usage.home_dir(), "sessions")), "*.json"))
    unknown = facts.state == sessionfacts.UNKNOWN and bool(registry)
    if unknown and not keep_sessions:
        s.refuse("Claude's session files cannot be read, so it is unknown whether a session is open here "
                 "(--keep-sessions goes ahead).")
    roots = [s.old, s.new] + ([s.disk] if s.disk else [])
    for wt in s.worktrees:
        roots += [wt["old"], wt["new"], wt["disk"]] if wt["missing"] != TAKEN else []
    live_ids = s.live_ids = frozenset(e.session_id for e in facts.live)
    caller = os.environ.get("CLAUDE_CODE_SESSION_ID") or ""
    drivers, working = set(), []
    for label, task in project_tasks(s):
        path = os.path.join(task, "status.md")
        text = read_text(path)
        if st.classify(text, task) in st.INDEX_TERMINAL:
            continue
        driver = status_field(text, st.DRIVER_FIELD)
        drivers.add(driver)
        try:
            rows = st.Status.load(path).roles()
        except OrchError:
            continue
        busy = [name for name, row in rows if row.get("state") in WORKING and not name.startswith("orchestrator")]
        if busy:
            working.append((label, ", ".join(busy), driver))
    for label, who, driver in working:
        if driver in live_ids or unknown:
            s.refuse("An agent is working on %s (%s); wait for it to finish." % (label, who))
        else:
            s.notes.append("%s still marks %s as working, but its session is gone; the task resumes as usual."
                           % (label, who))
    seen = set()
    for e in facts.live:
        cwds = [s.place(e.cwd), s.place(os.path.realpath(e.cwd))]
        inside = any(under(c, r) for c in cwds for r in roots)
        if not (inside or e.session_id in drivers) or (e.session_id, e.cwd) in seen:
            continue
        seen.add((e.session_id, e.cwd))
        s.live.append(e)
        if e.session_id != caller and not keep_sessions:
            s.refuse("Another Claude session is open here: %s (%s) in %s; close it, or add --keep-sessions if it is "
                     "idle." % (e.session_id[:8], e.name or "unnamed", tilde(e.cwd)))
    in_old = [e for e in s.live if any(under(s.place(c), s.old) for c in (e.cwd, os.path.realpath(e.cwd)))]
    if in_old:
        s.keep_links.append((s.old, s.new, sorted(set(e.session_id for e in in_old))))
    chats = []
    for old_folder, new_folder, merge, _ in s.chats:
        used = [e.session_id for e in s.live
                if encode(e.cwd) == os.path.basename(old_folder)
                or os.path.isfile(os.path.join(old_folder, e.session_id + ".jsonl"))]
        if used and merge:              # no link can stand at a folder that stays
            s.left_chats.append((old_folder, "a running session uses it and the new folder exists too; run this "
                                             "command again when that session is closed"))
            continue
        chats.append((old_folder, new_folder, merge, bool(used)))
        if used:
            s.keep_links.append((old_folder, new_folder, sorted(set(used))))
    s.chats = chats
    for old_folder, new_folder in s.done_chats:     # moved by a run that stopped before it left the link
        used = [e.session_id for e in s.live if under(s.place(e.cwd), s.old) and not real_dir(old_folder)
                and (encode(e.cwd) == os.path.basename(old_folder)
                     or os.path.isfile(os.path.join(new_folder, e.session_id + ".jsonl")))]
        if used:
            s.keep_links.append((old_folder, new_folder, sorted(set(used))))


# -- texts ----------------------------------------------------------------------------------------

def tasks_root_names():
    """Every name the tasks folder has: itself, its real path, and links in Claude's folder that reach it."""
    root = os.path.abspath(orch_root())
    real = os.path.realpath(root)
    names = [root, real]
    for name in listdir(claude_home()):
        path = os.path.join(claude_home(), name)
        if is_link(path) and os.path.realpath(path) == real:
            names.append(path)
    return list(dict.fromkeys(names))


def id_names(move):
    """(task and lesson names, other entries) of a moved folder."""
    ids, others = set(), set()
    for folder in move.existing():
        for name in listdir(folder):
            if name.startswith("."):
                continue
            path = os.path.join(folder, name)
            (ids if real_dir(path) and name != "lessons" else others).add(name)
        ids.update(n[:-3] for n in listdir(os.path.join(folder, "lessons")) if n.endswith(".md"))
    return ids, others - ids


def build_rules(s):
    rules = {}
    add_path(rules, s.old, s.new)
    for root in tasks_root_names():
        for m in s.tasks:
            add_path(rules, os.path.join(root, m.old_name), os.path.join(root, m.new_name), parent=orch_root())
    if s.docs:
        add_path(rules, s.docs[0], s.docs[1])
    for old, new in [(c[0], c[1]) for c in s.chats] + s.done_chats:
        add_path(rules, old, new)
    ids = {}
    for m in s.tasks:
        if m.old_name == m.new_name:
            continue
        names, others = id_names(m)
        ids[m.old_name] = (m, names, others)
    for old_name, (m, names, others) in sorted(ids.items()):
        entries = names | others
        for name in entries:
            longer = [old_name + "/" + n for n in entries if n != name and n.startswith(name)]
            add_id(rules, old_name + "/" + name, m.new_name + "/" + name, "id" if name in names else "entry", longer)
    # a folder with a 4-hex ending is also written without it (project-map reads ids that way)
    for old_name, (m, names, _) in sorted(ids.items()):
        if old_name == s.old_name or old_name[len(s.old_name):] != m.new_name[len(s.new_name):]:
            continue
        for name in names:
            key = s.old_name + "/" + name
            if key not in rules and not real_dir(os.path.join(orch_root(), s.old_name, name)):
                add_id(rules, key, s.new_name + "/" + name, "id")
    return rules


def walk_files(root, keep):
    """Files under `root`, without dot folders, links, and (below a project folder) briefs and artifacts."""
    for folder, dirs, files in os.walk(root):
        deep = os.path.relpath(folder, root) != "."
        dirs[:] = sorted(d for d in dirs if not d.startswith(".") and not (deep and d in ("briefs", "artifacts")))
        for name in sorted(files):
            path = os.path.join(folder, name)
            if keep(name) and not os.path.islink(path):
                yield path


def searched_files(s):
    """(store key, path) of every file that may hold a path or an id."""
    def plain(folder, pattern):
        for path in sorted(glob.glob(os.path.join(glob.escape(folder), pattern))):
            if os.path.isfile(path) and not os.path.islink(path):
                yield path

    for path in walk_files(orch_root(), lambda n: n.endswith((".md", ".jsonl")) and n != "routes.jsonl"):
        yield "tasks", path
    for entry in s.docs_entries:
        for path in walk_files(entry, lambda n: n.endswith(".md") or n == ".home"):
            yield "docs", path
    for folder in (sessions.store_dir(), os.path.join(sessions.store_dir(), "fresh-due")):
        for path in plain(folder, "*.json"):
            yield "sessions", path
    for path in plain(pa_store.root(), "pa-*.json"):
        yield "agents", path
    for key, path in (("deps", deps.store_path()), ("map", taskmap.log_path())):
        if os.path.isfile(path) and not os.path.islink(path):
            yield key, path


def needles(name):
    """Every pair for a folder of this name holds one of these, so a file without any is not read further."""
    return [form.encode("utf-8", "surrogateescape") for word in (name, encode(name)) for form in [word] + escaped(word)]


def journal_repo(s):
    """A rule for the `repo` field of the renamed folders' own journals, as {folder: (regex, new name)}."""
    out = {}
    for m in s.tasks:
        if m.old_name == m.new_name:
            continue
        for old_form in [m.old_name] + escaped(m.old_name):
            pattern = re.compile(r'("repo"\s*:\s*")%s(")' % re.escape(old_form))
            for folder in (m.old_dir, m.new_dir):
                out.setdefault(folder, []).append((pattern, m.new_name))
    return out


def ascii_json(path):
    """Whether this file's writer escapes every character that is not ASCII; the others write them as they are."""
    return path == deps.store_path() or os.path.dirname(path) == pa_store.root()


def rewrite(s, replacer, fields, path, data):
    """The new bytes of one file."""
    text = data.decode("utf-8", "surrogateescape")
    new_text, _ = replacer.replace(text, path.endswith((".json", ".jsonl")), ascii_json(path))
    if os.path.basename(path) == "journal.jsonl":
        for folder, rules in fields.items():
            if under(path, folder):
                for pattern, name in rules:
                    written = json.dumps(name, ensure_ascii=False)[1:-1]
                    new_text = pattern.sub(lambda m: m.group(1) + written + m.group(2), new_text)
    return new_text.encode("utf-8", "surrogateescape")


def written_again(s, path, before, after):
    """`path` is a live session's record and only the fields its hooks write again (`cwd`, `transcript`) differ."""
    if os.path.dirname(path) != sessions.store_dir() or os.path.basename(path)[:-len(".json")] not in s.live_ids:
        return False
    try:
        a, b = json.loads(before.decode("utf-8")), json.loads(after.decode("utf-8"))
        for rec in (a, b):
            for field in ("cwd", "transcript"):
                rec.pop(field, None)
    except (ValueError, AttributeError, TypeError):
        return False
    return a == b


def survey_texts(s, want_lines):
    rules = s.rules = build_rules(s)
    replacer, fields = Replacer(rules), journal_repo(s)
    old_needles, new_needles = needles(s.old_name), needles(s.new_name)
    back = None
    if not (s.by_hand or s.undo or s.stopped):
        back = Replacer({text: Rule(old, rule.kind) for old, rule in rules.items() for text in [rule.new] + rule.json})
    for key, path in searched_files(s):
        data = read_bytes(path)
        if data is None:
            continue
        if back is not None and any(n in data for n in new_needles):
            if back.replace(data.decode("utf-8", "surrogateescape"), path.endswith((".json", ".jsonl")))[1]:
                s.held_new += 1
        if not any(n in data for n in old_needles):
            continue
        changed = rewrite(s, replacer, fields, path, data)
        if changed == data:
            continue
        s.files[key].append(path)
        spelled = json.dumps(s.old_name)[1:-1]
        if not s.old_name.isascii() and not ascii_json(path) and spelled.encode("ascii") in data:
            s.escaped_old = True
        if written_again(s, path, data, changed):
            s.live_only.add(path)
        if want_lines:
            before, after = data.split(b"\n"), changed.split(b"\n")
            for number, (a, b) in enumerate(zip(before, after), 1):
                if a != b:
                    s.lines.append((path, number, a.decode("utf-8", "replace"), b.decode("utf-8", "replace")))


# -- what stays by hand ---------------------------------------------------------------------------

def other_docs(s):
    """The files of the docs store outside this project's own entry that name an old path or task id, by the rules
    the texts are changed with."""
    own = s.docs_entries + list(s.docs[:2] if s.docs else ())
    replacer, wanted = Replacer(s.rules), needles(s.old_name)
    out = []
    for path in walk_files(docs_store(), lambda n: n.endswith(".md") or n == ".home"):
        if any(under(path, entry) for entry in own):
            continue
        data = read_bytes(path)
        if data is not None and any(n in data for n in wanted):
            if replacer.replace(data.decode("utf-8", "surrogateescape"))[1]:
                out.append(tilde(path))
    return out


def survey_yours(s):
    """Texts and settings that name the old path, which this command never changes."""
    rules = {}
    add_path(rules, s.old, s.new)
    replacer = Replacer(rules)
    found = []

    def mentions(path):
        data = read_bytes(path)
        if data is not None and os.path.isfile(path):
            if replacer.replace(data.decode("utf-8", "surrogateescape"), path.endswith(".json"))[1]:
                found.append(tilde(path))

    home = claude_home()
    for pattern in ("*.md", "settings*.json", os.path.join("*", "*.md")):
        for path in sorted(glob.glob(os.path.join(glob.escape(home), pattern))):
            if (not os.path.islink(path) and os.path.relpath(path, home).split(os.sep)[0] not in ("projects", "plugins")
                    and not under(os.path.realpath(path), os.path.realpath(data_root()))
                    and not under(os.path.realpath(path), os.path.realpath(orch_root()))):
                mentions(path)
    mentions(os.path.join(user_home(), ".gitconfig"))
    for repo in s.repos:
        mentions(os.path.join(repo, ".git", "config"))
        mentions(os.path.join(repo, ".mcp.json"))
        for path in sorted(glob.glob(os.path.join(glob.escape(repo), ".claude", "settings*.json"))):
            mentions(path)
        hooks = os.path.join(repo, ".git", "hooks")
        for name in listdir(hooks):
            path = os.path.join(hooks, name)
            if is_link(path):
                full = led_to(s, hooks, readlink(path))[0]
                there = moved_target(s, full, s.moved_places()) or full
                if os.path.normpath(os.path.join(s.at(hooks), readlink(path))) != there:
                    found.append(tilde(path) + " (a link)")
    if found:
        s.yours.append("Change the old path yourself in: %s." % ", ".join(found))
    theirs = other_docs(s)
    if theirs:
        s.yours.append("Private docs outside this project's own entry name the old path or one of its tasks, and are "
                       "not changed: %s." % ", ".join(theirs))
    config = os.path.join(claude_home(), ".claude.json")
    if not os.environ.get("ORCH_CLAUDE_HOME"):
        config = os.path.join(user_home(), ".claude.json")
    try:
        with open(config, encoding="utf-8") as fh:
            projects = json.load(fh).get("projects") or {}
        kept = [p for p, v in projects.items() if under(s.place(p), s.old) and isinstance(v, dict)
                and (v.get("mcpServers") or v.get("allowedTools"))]
    except (OSError, ValueError, AttributeError):
        kept = []
    if kept:
        s.yours.append("Claude's settings hold MCP servers or allowed tools for %s; add them again for the new path."
                       % ", ".join(tilde(p) for p in sorted(kept)))
    if s.by_hand and is_link(s.old) and not any(k[0] == s.old for k in s.keep_links) and not any(
            k.get("path") == s.old for r in s.records for k in r["links"]):
        s.yours.append("%s is still a link to the new folder; remove it when nothing uses it." % tilde(s.old))
    s.yours.append("Claude asks once whether you trust the folder at its new place.")
    deny = [line.strip().casefold() for line in read_text(denylist_path()).splitlines()]
    deny = [line for line in deny if line and not line.startswith("#")]
    def listed(word):
        pattern = re.compile(r"(?<![a-z0-9])%s(?![a-z0-9])" % re.escape(word.casefold()))
        return any(pattern.search(line) for line in deny)

    if listed(s.old_name) and not listed(s.new_name):
        s.yours.append("The public-name denylist has the old name but not the new one; add it.")


def survey(old_arg, new_arg, keep_sessions=False, want_lines=False):
    """Everything a rename of `old_arg` to `new_arg` (a name or a path) would do, and every reason to refuse."""
    typed = canonical(old_arg)
    old = typed if is_link(typed) else spelled(typed)       # a link at OLD does not say how the folder was spelled
    if not (os.sep in new_arg or new_arg.startswith("~") or new_arg in (".", "..")):
        new = os.path.join(os.path.dirname(old), new_arg)
    else:
        new = canonical(new_arg)
    if not same_entry(new, old):                            # else only the case differs, which check_paths refuses
        new = spelled(new)
    s = Survey(old, new, typed)
    s.records = records()
    if ON_WINDOWS:
        s.refuse("orch rename does not run on Windows yet; rename by hand.")
        return s
    with clean_git_env():
        check_paths(s)
        if s.disk is None or not s.new_name or old == new:
            return s
        survey_repos(s)
        check_spelling(s)
        survey_tasks(s)
        if s.by_hand:
            check_same_project(s)
        survey_docs(s)
        survey_chats(s)
        survey_checkins(s)
        survey_sessions(s, keep_sessions)
        survey_home_links(s)                                # it needs the chat folders that do move
        survey_texts(s, want_lines)
        survey_yours(s)
    return s


# -- the preview ----------------------------------------------------------------------------------

def report(s, old_arg, new_arg, out, applied=False, keep_sessions=False):
    def say(text):
        out.append(text)

    say("orch rename %s -> %s%s" % (tilde(s.old), tilde(s.new), "" if applied else " (preview: nothing is changed)"))
    if s.disk is None or ON_WINDOWS:
        say("")
        report_refusals(s, say)
        return
    if s.by_hand:
        say("The folder is already at the new place; only the rest runs.")
    if s.undo:
        say("This undoes an earlier rename; its link at the new place goes away.")
    if not s.left_to_do():
        say("Nothing left to do.")
    say("")
    if not s.by_hand:
        say("Folder: %s -> %s" % (tilde(s.old), tilde(s.new)))
    present = [w for w in s.worktrees if not w["missing"]]
    if present:
        say("Git worktrees repaired (%d): %s" % (len(present), ", ".join(tilde(w["new"]) for w in present)))
    for w in s.worktrees:
        if w["missing"]:
            say("Git worktree skipped, %s: %s" % (w["missing"], tilde(w["old"])))
    for m in s.tasks:
        if m.old_name != m.new_name and not m.done:
            say("Task folder: %s -> %s%s" % (m.old_name, m.new_name, " (merged, task by task)" if m.merge else ""))
    if s.docs and not s.docs[2]:
        say("Docs folder: %s -> %s; the .agent links follow." % (os.path.basename(s.docs[0]),
                                                                  os.path.basename(s.docs[1])))
    for old, new, merge, _ in s.chats:
        say("Claude chat folder: %s -> %s%s" % (os.path.basename(old), os.path.basename(new),
                                                " (entries it lacks are added)" if merge else ""))
    for folder, why in s.left_chats:
        say("Claude chat folder left, %s: %s" % (why, os.path.basename(folder)))
    through = [k for k in s.agent_links if not (s.docs and os.path.basename(k[2]) == s.new_name)]
    for link, _, target in through + s.home_links:
        say("Link re-pointed: %s -> %s" % (tilde(link), tilde(target)))
    for path, target, ids in s.keep_links:
        say("A link stays at %s while session %s runs." % (tilde(path), ", ".join(i[:8] for i in ids)))
    if s.checkins:
        say("Reminder pacing files renamed: %d" % len(s.checkins))
    counts = ["%d %s" % (len(s.files[key]), label) for key, label in STORES if s.files[key]]
    say("Files that change: %s." % (", ".join(counts) if counts else "none"))
    say("Left as it is: old briefs, screenshots and other artifacts, raw logs and chat text.")
    say("")
    say("Do by hand:")
    for line in s.yours:
        say("  " + line)
    for line in s.notes:
        say("Note: " + line)
    if s.merged:
        say("Note: two task folders are merged; swapping the names does not split them again.")
    home = os.path.realpath(user_home())
    if under(s.old, home) and not under(s.new, home):
        say("Note: the new place is outside your home folder, so `~/` paths become absolute; swapping the names back "
            "leaves them absolute.")
    if s.held_new:
        say("Note: %d file(s) already name the new path or id; swapping the names back also changes those."
            % s.held_new)
    if s.escaped_old:
        say("Note: some files spell the old name with \\uXXXX codes; swapping the names back writes the letters "
            "themselves there (same content, not the same bytes).")
    if s.lines:
        say("")
        say("Lines that would change:")
        for path, number, before, after in s.lines:
            say("  %s:%d" % (tilde(path), number))
            say("    - %s" % before)
            say("    + %s" % after)
    say("")
    if s.refusals:
        report_refusals(s, say)
        return
    args = "%s %s%s" % (quote(old_arg), quote(new_arg), " --keep-sessions" if keep_sessions else "")
    if s.left_to_do() and not applied:
        say("To do it: orch rename %s --apply" % args)
        say("To undo: orch rename %s %s --apply" % (quote(s.new), quote(s.old)))


def quote(arg):
    return arg if re.fullmatch(r"[\w./~+@%:=\-]+", arg) else "'%s'" % arg.replace("'", "'\\''")


def report_refusals(s, say):
    say("Refused:")
    for line in s.refusals:
        say("  - " + line)


# -- doing it -------------------------------------------------------------------------------------

def place_link(s, path):
    """The link a live session needs at `path`, which has just moved (or moved in a run that stopped)."""
    for at, target, _ in s.keep_links:
        if at != path:
            continue
        if not os.path.lexists(at):
            os.symlink(target, at)
        elif not is_link(at) or os.path.realpath(at) != os.path.realpath(target):
            s.problems.append("No link could be left at %s: something else is there now." % tilde(at))


FRESH = ".orch-new"


def repoint(link, target):
    """Point an existing link elsewhere in one step, so there is never none."""
    fresh = link + FRESH
    if is_link(fresh):                          # from a run that stopped right here
        remove_link(fresh)
    os.symlink(target, fresh)
    os.replace(fresh, link)


def backup(s):
    """Save every file about to change and what this run will do; returns the folder. rename.json comes last."""
    while True:
        stamp = datetime.datetime.now(datetime.timezone.utc).strftime("%Y%m%dT%H%M%S.%fZ")
        folder = os.path.join(backups_dir(), "rename-" + stamp)
        try:
            os.mkdir(folder, 0o700)
            break
        except FileExistsError:
            continue
    os.chmod(folder, 0o700)
    paths = [p for files in s.files.values() for p in files]
    paths += [link for link, _, _ in s.home_links + s.agent_links]
    for wt in s.worktrees:
        if not wt["missing"]:
            paths.append(os.path.join(wt["disk"], ".git"))
            gitdir = swap(linked_gitdir(wt["disk"]) or "", s.old, s.disk)
            paths += [p for p in [os.path.join(gitdir, "gitdir")] if os.path.isfile(p)]
    with tarfile.open(os.path.join(folder, "files.tgz"), "w:gz", compresslevel=1) as tar:
        for path in dict.fromkeys(paths):
            tar.add(path, recursive=False)
    write_record(folder, {
        "v": 1, "old": s.old, "new": s.new, "moves": s.moves(), "finished": None,
        "links": [{"path": path, "target": target, "serves": s.old, "sessions": ids}
                  for path, target, ids in s.keep_links]})
    return folder


def write_record(folder, record):
    write_atomic(os.path.join(folder, "rename.json"),
                 (json.dumps(record, indent=2, ensure_ascii=False) + "\n").encode("utf-8", "surrogateescape"), 0o600)


def move_folder(s):
    if s.disk == s.old:
        if s.undo and is_link(s.new):       # the link an earlier run recorded (check_paths)
            remove_link(s.new)
        os.rename(s.old, s.new)
    place_link(s, s.old)


def repair_worktrees(s):
    by_repo = {}
    for wt in s.worktrees:
        if not wt["missing"]:
            by_repo.setdefault(s.at(wt["repo"]), []).append(wt["new"])
    for repo, paths in sorted(by_repo.items()):
        # A relative path that a link at OLD still makes good is no error to git, and stays. In the other form every
        # path is rewritten; the second call then writes them as the repository is set. Both answer 0 also when they
        # repaired nothing; check() judges.
        for form in (("-c", "worktree.useRelativePaths=false"), ()):
            git_output(repo, *form, "worktree", "repair", *paths)


def move_docs(s):
    if s.docs:
        old_entry, new_entry, done = s.docs
        if not done:
            os.rename(old_entry, new_entry)
        s.docs_entries = [new_entry if e == old_entry else e for e in s.docs_entries]
    for base in s.repos + [w["old"] for w in s.worktrees if w["linked"]]:
        fresh = os.path.join(s.at(base), ".agent" + FRESH)
        if is_link(fresh):                      # from a run that stopped in repoint(); this one may not point it anew
            remove_link(fresh)
    for link, _, target in s.agent_links:
        repoint(s.at(link), target)


def move_missing(src, dst):
    """Move the entries of `src` that `dst` lacks."""
    for name in movable(src, dst):
        os.rename(os.path.join(src, name), os.path.join(dst, name))


def merge_tasks(s, m):
    """The entries of one task folder into the other one of the same project; the emptied folder goes."""
    for name in listdir(m.old_dir):
        src, dst = os.path.join(m.old_dir, name), os.path.join(m.new_dir, name)
        if name in GENERATED:
            continue
        if not os.path.lexists(dst):
            os.rename(src, dst)
        elif name == "lessons" and real_dir(src) and real_dir(dst):
            move_missing(src, dst)
            if set(listdir(src)) <= {".DS_Store"}:
                drop_emptied(src)
    left = [n for n in listdir(m.old_dir) if n not in GENERATED]
    if left:
        s.problems.append("Task folder %s still holds: %s." % (m.old_name, ", ".join(left)))
    else:
        drop_emptied(m.old_dir)


def drop_emptied(folder):
    """Remove a merged folder that holds only generated files; repo.json, which says whose it is, goes last."""
    for name in sorted(listdir(folder), key=lambda n: n == REPO_JSON):
        os.unlink(os.path.join(folder, name))
    os.rmdir(folder)


def move_tasks(s):
    for m in s.tasks:
        if m.done or m.old_name == m.new_name:
            continue
        if m.merge:
            merge_tasks(s, m)
        else:
            os.rename(m.old_dir, m.new_dir)


def move_checkins(s):
    for old, new in s.checkins:
        if not os.path.lexists(new):
            os.rename(old, new)


def move_chats(s):
    for old, new, merge, _ in s.chats:
        if merge:
            move_missing(old, new)
            continue
        if is_link(new):                    # a link to the old folder (survey_chats)
            remove_link(new)
        os.rename(old, new)
        place_link(s, old)
    for old, _ in s.done_chats:
        place_link(s, old)


def task_locks(path):
    """The task folders `path` lies in, the outer one first."""
    root = orch_root()
    if not under(path, root):
        return []
    parts = os.path.relpath(path, root).split(os.sep)
    folders = [os.path.join(root, *parts[:i]) for i in range(2, len(parts))]
    return [f for f in folders if os.path.isfile(os.path.join(f, "status.md"))]


@contextlib.contextmanager
def writers_locked(key, path):
    """The lock the writers of this file take."""
    with contextlib.ExitStack() as held:
        if key == "tasks":
            for folder in task_locks(path):
                held.enter_context(TaskLock(folder))
        elif key == "agents":
            held.enter_context(pa_store.lock())
        elif key == "deps":
            held.enter_context(TaskLock(deps.store_dir()))
        yield


def parses(data):
    try:
        json.loads(data.decode("utf-8"))
        return True
    except (ValueError, RecursionError):
        return False


def still_json(path, before, after):
    """No JSON that parsed is broken by the change."""
    if path.endswith(".json"):
        return parses(after) or not parses(before)
    if path.endswith(".jsonl"):
        pairs = zip(before.split(b"\n"), after.split(b"\n"))
        return all(parses(b) or not parses(a) for a, b in pairs if a != b)
    return True


def stamp_of(info):
    return info.st_ino, info.st_size, info.st_mtime_ns


def replace_file(path, data, info):
    """New bytes under the mode and times in `info`, in one step: ACTIVE.md and `orch current` judge age by the times."""
    fresh = os.path.join(os.path.dirname(path), ".%s.orch-new" % os.path.basename(path))
    write_atomic(fresh, data, info.st_mode & 0o7777)
    os.utime(fresh, ns=(info.st_atime_ns, info.st_mtime_ns))
    os.replace(fresh, path)


def change_file(s, replacer, fields, path):
    """Rewrite one file in place with its mode and times. What another process adds meanwhile is kept."""
    for _ in range(5):
        with open(path, "rb") as fh:
            seen = os.fstat(fh.fileno())
            data = fh.read()
            changed = rewrite(s, replacer, fields, path, data)
            if changed == data:
                return
            if not still_json(path, data, changed):
                s.problems.append("Left alone, it would no longer be valid JSON: %s" % tilde(path))
                return
            if stamp_of(os.stat(path)) != stamp_of(seen):
                continue
            replace_file(path, changed, seen)
            late = os.fstat(fh.fileno())
            if late.st_size != seen.st_size:        # added to the replaced file between the look and the write
                fh.seek(0)
                replace_file(path, rewrite(s, replacer, fields, path, fh.read()), late)
            return
    raise OrchError("%s keeps changing" % tilde(path), 3)


def change_texts(s):
    replacer, fields, wanted = Replacer(s.rules), journal_repo(s), needles(s.old_name)
    for key, path in list(searched_files(s)):
        data = read_bytes(path)
        if data is not None and any(n in data for n in wanted):
            with contextlib.suppress(FileNotFoundError):        # gone since it was listed
                with writers_locked(key, path):
                    change_file(s, replacer, fields, path)


def change_home_links(s):
    for link, _, target in s.home_links:
        repoint(link, target)


def regenerate(s):
    """What orch generates from the records. A failure is a warning: the next merge or `orch map build` repeats it."""
    store = docs_store()
    if (s.docs or s.files["docs"] or (s.unfinished and s.docs_entries)) and os.path.isdir(os.path.join(store, ".git")):
        try:
            with contextlib.redirect_stdout(io.StringIO()):
                docs.cmd_commit(types.SimpleNamespace(message="rename: %s -> %s" % (s.old_name, s.new_name)))
        except (OrchError, OSError) as exc:
            warn_stderr("docs store not committed: %s" % exc)
    renamed = set(m.new_name for m in s.tasks if m.old_name != m.new_name)
    try:
        for label, scope, folder in lessons.scope_roots(orch_root()):
            if scope == "global" or label in renamed:
                lessons.write_index(folder, scope)
    except Exception as exc:
        warn_stderr("LESSONS.md not regenerated: %s" % exc)
    try:
        index = taskmap.Index(orch_root())
        taskmap.build(index, sorted(set(t.project for t in index.tasks)), warn_stderr)
    except Exception as exc:
        warn_stderr("map pages not built: %s" % exc)
    refresh_index(warn_stderr)


# Tests stop a run after each of these and run it again.
STEPS = (("folder", move_folder), ("worktrees", repair_worktrees), ("docs", move_docs), ("tasks", move_tasks),
         ("pacing files", move_checkins), ("chats", move_chats), ("texts", change_texts),
         ("links", change_home_links), ("indexes", regenerate))


# -- the check ------------------------------------------------------------------------------------

LISTED = 10


def leftovers(s):
    """(places that still hold an old path or id, places to look at), read from the disk with pairs built anew."""
    replacer, fields, wanted = Replacer(build_rules(s)), journal_repo(s), needles(s.old_name)
    names = [(m.old_name, sorted(id_names(m)[0], key=len, reverse=True)) for m in s.tasks if m.old_name != m.new_name]
    loose = [re.compile("/%s/(?:%s)(?![\\w-])" % (re.escape(old), "|".join(map(re.escape, ids)))) for old, ids in names
             if ids]
    hits, look = [], []
    for _, path in searched_files(s):
        data = read_bytes(path)
        if data is None:
            if os.path.lexists(path):
                hits.append("%s (cannot be read)" % tilde(path))
            continue
        if not any(n in data for n in wanted):
            continue
        changed = rewrite(s, replacer, fields, path, data)
        if changed != data and not written_again(s, path, data, changed):
            number = next(i for i, (a, b) in enumerate(zip(data.split(b"\n"), changed.split(b"\n")), 1) if a != b)
            hits.append("%s:%d" % (tilde(path), number))
        for number, line in enumerate(changed.decode("utf-8", "replace").split("\n"), 1):
            if any(pattern.search(line) for pattern in loose):
                look.append("%s:%d" % (tilde(path), number))
    return hits, look


def some(places):
    return ", ".join(places[:LISTED]) + (", and %d more" % (len(places) - LISTED) if len(places) > LISTED else "")


def check(s, say):
    """One line each for worktrees, docs link, tasks and leftovers; returns whether all is well."""
    ok = not s.problems
    present = [w for w in s.worktrees if not w["missing"]]
    for wt in present:
        wt["disk"] = wt["new"]
    broken = [w["new"] for w in s.broken_worktrees()]
    broken += [w["new"] for w in present
               if w["new"] not in broken and git_output(w["new"], "rev-parse", "--show-toplevel") is None]
    lost = [w["old"] for w in s.worktrees if w["lost"]]
    ok = ok and not broken and not lost
    say("Worktrees: %s" % ("git cannot use %s" % some([tilde(p) for p in broken]) if broken
                           else "%d of %d work" % (len(present), len(present)) if present else "none"))
    if lost:
        say("Worktrees not found: %s. In the project, run `git worktree repair` with the folder of each, or `git "
            "worktree prune` when they are gone." % some([tilde(p) for p in lost]))
    store, links, dangling = os.path.realpath(docs_store()), 0, []
    for base in [s.at(r) for r in s.repos] + [w["new"] for w in s.worktrees if w["linked"]]:
        link = os.path.join(base, ".agent")
        if link in s.agent_led and (not os.path.isdir(link) or crosses(link, s.old)):   # or only through the link there
            dangling.append(tilde(link))
        elif os.path.isdir(link) and is_link(link) and os.path.dirname(os.path.realpath(link)) == store:
            links += 1
    if s.docs and not real_dir(s.docs[1]):
        dangling.append(tilde(s.docs[1]))
    dangling += [tilde(link) for link, _, target in s.home_links if not is_link(link) or readlink(link) != target]
    ok = ok and not dangling
    say("Docs link: %s" % ("broken: %s" % some(dangling) if dangling else "%d work" % links if links else "none"))
    renamed = [m for m in s.tasks if m.old_name != m.new_name]
    wrong = [m.new_name for m in renamed if not real_dir(m.new_dir) or os.path.lexists(m.old_dir)]
    ok = ok and not wrong
    say("Tasks: %s" % ("not moved completely: %s" % ", ".join(wrong) if wrong else
                       ", ".join("%d in %s" % (len(task_dirs(m.new_dir)), m.new_name) for m in s.tasks) or "none"))
    hits, look = leftovers(s)
    ok = ok and not hits
    say("Leftovers: %s" % ("%d file(s) still name the old path or id: %s" % (len(hits), some(hits)) if hits
                           else "none"))
    if look:
        say("Please look, the old name is part of another text here (%d): %s" % (len(look), some(look)))
    for text in s.problems:
        say(text)
    return ok


def waits(s):
    """The renamed tasks a running `orch usage wait` still watches under the old name."""
    out = []
    for m in s.tasks:
        if m.old_name != m.new_name:
            for task in task_dirs(m.new_dir):
                name = os.path.basename(task)
                if usage.wait_armed(usage.state_dir(), usage.wait_key(m.old_name, name)):
                    out.append("%s/%s" % (m.new_name, name))
    return out


def apply(ns):
    def surveyed():
        """The survey, and the exit code when it ends the run."""
        s = survey(ns.old, ns.new, keep_sessions=ns.keep_sessions, want_lines=ns.lines)
        code = 2 if s.refusals else None if s.left_to_do() else 0
        if code is not None:
            out = []
            report(s, ns.old, ns.new, out)
            print("\n".join(out))
        return s, code

    s, code = surveyed()
    if code is not None:
        return code
    os.makedirs(backups_dir(), exist_ok=True)
    with TaskLock(backups_dir()):               # a second rename waits here and then surveys what this one left
        s, code = surveyed()
        if code is not None:
            return code
        return run(s, ns)


def run(s, ns):
    try:
        folder = backup(s)
    except (OSError, tarfile.TarError) as exc:
        raise OrchError("the backup failed (%s); nothing was changed" % exc, 3)
    out = []
    report(s, ns.old, ns.new, out, applied=True)
    print("\n".join(out), flush=True)
    again = "Run the same command again; the backup is in %s." % tilde(folder)
    try:
        cwd = os.getcwd()
    except OSError:
        cwd = None
    os.chdir(os.sep)                            # the caller may stand in the folder that moves
    try:
        with clean_git_env():
            for name, step in STEPS:
                try:
                    step(s)
                except (OSError, OrchError) as exc:
                    print("Stopped at the %s: %s" % (name, exc))
                    print(again)
                    return 3
            print("Checked:")
            ok = check(s, lambda text: print("  " + text))
        if not ok:
            print("Not everything is right. " + again)
            return 3
        with open(os.path.join(folder, "rename.json"), encoding="utf-8") as fh:
            record = json.load(fh)
        record["finished"] = now()
        write_record(folder, record)
        watched = waits(s)
        if watched:
            print("Start `orch usage wait` again for: %s." % ", ".join(watched))
        print("Dev servers, .venv and build folders of the project may need a restart or a rebuild.")
        print("Done. The backup is in %s. To undo: orch rename %s %s --apply"
              % (tilde(folder), quote(s.new), quote(s.old)))
        return 0
    finally:
        if cwd is not None:
            with contextlib.suppress(OSError):
                os.chdir(swap(cwd, s.old, s.new) if os.path.isdir(swap(cwd, s.old, s.new)) else cwd)


# -- the links left for live sessions -------------------------------------------------------------

def may_change():
    """The installed copy, or one told where both orch's data and Claude's folder are."""
    return is_live() or bool(os.environ.get("ORCH_DATA") and os.environ.get("ORCH_CLAUDE_HOME"))


def recorded_links():
    """{(path, target): (project folders served, session ids)} of the recorded links that still stand as recorded,
    every run's entry for one link joined."""
    out = {}
    for record in records():
        for link in record["links"]:
            path, target, serves = link.get("path"), link.get("target"), link.get("serves")
            if not all(isinstance(v, str) and os.path.isabs(v) for v in (path, target, serves)):
                continue
            if not is_link(path):
                continue
            if os.path.normpath(os.path.join(os.path.dirname(path), readlink(path))) != os.path.normpath(target):
                continue
            folders, ids = out.setdefault((path, target), (set(), set()))
            folders.add(serves)
            ids.update(i for i in link.get("sessions") or [] if isinstance(i, str))
    return out


def live_sessions():
    """The sessionfacts entries of the live sessions; None when the registry cannot be read."""
    try:
        names = os.listdir(os.path.join(usage.home_dir(), "sessions"))
    except OSError:
        return None
    facts = sessionfacts.read()
    if facts.state == sessionfacts.UNKNOWN and any(n.endswith(".json") for n in names):
        return None
    return facts.live


def may_clean():
    """Whether there is a link `clean` would look at. Writes nothing."""
    return may_change() and bool(recorded_links())


def clean(out=print):
    """Remove each recorded link that no session needs: none recorded with it is live, and no live session's folder is
    at or below the project folder it serves (as text: the real path is the new one). Only links are ever removed."""
    if not may_clean():
        return
    with TaskLock(backups_dir()):               # never while a rename runs
        links = recorded_links()
        live = live_sessions()
        if live is None:
            if links:
                out("Claude's session files cannot be read; the links of earlier renames stay.")
            return
        for (path, target), (folders, ids) in sorted(links.items()):
            if any(e.session_id in ids or any(under(fold(e.cwd), fold(f)) for f in folders) for e in live):
                continue
            remove_link(path)
            out("Removed the link %s -> %s; no session needs it." % (tilde(path), tilde(target)))


def cmd_rename(ns, extra):
    if ns.clean:
        if ns.old or ns.new or ns.apply or ns.keep_sessions or ns.lines:
            raise OrchError("usage: orch rename --clean (alone)", 1)
        if not may_change():
            raise OrchError("development copy: --clean needs both ORCH_DATA and ORCH_CLAUDE_HOME set", 1)
        clean()
        return 0
    if not (ns.old and ns.new):
        raise OrchError("usage: orch rename OLD NEW [--apply] [--keep-sessions] [--lines], or orch rename --clean", 1)
    if ns.apply:
        if not may_change():
            raise OrchError("development copy: --apply needs both ORCH_DATA and ORCH_CLAUDE_HOME set", 1)
        return apply(ns)
    s = survey(ns.old, ns.new, keep_sessions=ns.keep_sessions, want_lines=ns.lines)
    out = []
    report(s, ns.old, ns.new, out, keep_sessions=ns.keep_sessions)
    print("\n".join(out))
    return 2 if s.refusals else 0


def register(add):
    sp = add("rename", cmd_rename, "rename a project folder and everything orch keeps about it: preview; --apply does it")
    sp.add_argument("old", nargs="?", help="the project folder")
    sp.add_argument("new", nargs="?", help="a new name (same parent folder) or a path")
    sp.add_argument("--clean", action="store_true", help="remove the links an earlier rename left, once no session needs them")
    sp.add_argument("--apply", action="store_true", help="do what the preview lists")
    sp.add_argument("--keep-sessions", action="store_true", help="go ahead although another Claude session is open here")
    sp.add_argument("--lines", action="store_true", help="also print every line that would change")
