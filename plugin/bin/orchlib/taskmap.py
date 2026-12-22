"""orch map: what earlier tasks ran into on a file, a search over the older tasks of every project, and one page per
task, read each time from the task files (review.md, security-review.md, plan.md, roadmap.md, notes.md, status.md,
journal.jsonl, lessons/). Nothing is stored; `files` and `search` add one line to the map.jsonl log. One Reader is one
command's view of a project: the briefs and `orch map files` share its selection rules, so they cannot disagree. One
Index is the view of every project, for search and the pages. Python 3.9, standard library only."""
import json
import math
import os
import posixpath
import re
import time
from collections import Counter
from urllib.parse import quote

from . import cli
from . import dashboard
from . import findings as fd
from . import flow
from . import lessons as ls
from . import merge
from . import plan as pl
from . import prune
from . import status as st
from .paths import OrchError, expanduser, logs_dir, now, orch_root, status_repo_path, task_names, tilde, user_home
from .paths import writes_allowed

BUG_CAP, PER_FILE, DECISION_CAP = 6, 4, 2            # a brief's share
CMD_BUG_CAP, CMD_DECISION_CAP, CMD_TASKS = 12, 6, 5  # `orch map files`
SUMMARY_CHARS = 150
FEW_FILES = 3                                        # a step this narrow ties the decisions it cites to its files
RENAME_HOPS = 10
MILESTONE_RE = re.compile(r"^m(\d+)-")
FOLDER_HEX_RE = re.compile(r"-[0-9a-f]{4}$")          # a second folder of one repo name: `<name>-<4 hex>`
MAP_ID_RE = re.compile(r"^map/([A-Za-z0-9][A-Za-z0-9._\-]*)/([A-Za-z0-9][A-Za-z0-9._\-]*)(?:/(m\d+(?:-[\w.\-]+)?))?"
                       r"(?:/([FSD]\d+))?$")
RANK = {"critical": 4, "blocker": 3, "high": 3, "should-fix": 2, "medium": 2, "nit": 1, "low": 1}
MINOR = ("nit", "low")
REVIEW_FILES = (("review.md", False), ("security-review.md", True))
SEARCH_TASKS, SEARCH_LESSONS = 8, 3                   # what `orch map search` prints
PAGE_LINES = 120                                      # a task page
PAGE_STEPS, PAGE_DECISIONS, PAGE_NAMED = 25, 20, 10
LINK_TASKS, LINK_FILES, COMMON_SHARE = 8, 3, 0.25     # linked by file: newest, names shown, a file too common to link
PRIVATE_LINE = ("Names of other projects are private: never put one in a file of this repository, a test or a commit "
                "message.")


# -- paths ---------------------------------------------------------------------------------------

MARK = "\x00"                                  # stands for a root that was cut off the front of a path
LEFT = r"(?<![\w.~/\-\x00])"                       # what follows starts a path, not the middle of one
PLACEHOLDER_ROOT_RE = re.compile(LEFT + r"(?:<worktree>|<repo>|<wt>|\$WT|W|\.\.\.|\u2026)/")
ENTRY_SPLIT_RE = re.compile(r"[;,]|(?<!\S)(?:and|&|\+)(?!\S)")
FILLERS = ("also", "see", "with", "plus", "test", "code", "file")
NOT_IN_PATH = "\"'<>|*?$={}" + MARK
EXT_RE = re.compile(r"\.[A-Za-z]\w{0,19}$")
ABS_WORKTREE_RE = re.compile(r"^(.*?/[^/]*worktrees)/[^/]+/(.+)$")
REL_WORKTREE_RE = re.compile(r"^\.claude/worktrees/[^/]+/")
DRIVE_RE = re.compile(r"^[A-Za-z]:/")
MARKED_RE = re.compile(r"[^\s:#\"'<>|*?$={}\x00]+")
SPACED_RE = re.compile(r"[^:;,\x00\"<>|*?\n#]*?/[^/:\s]*\.[A-Za-z]\w{0,9}(?=$|[\s:#\"'.)])")
PROSE_RE = re.compile(r" (?:see|vs|with|also|in) ")
# a whole relative entry that is one file in a folder, with a space somewhere: nothing but its line numbers may follow
SPACED_ENTRY_RE = re.compile(r"\s*([^\s:;,\x00\"'<>|*?$={}#()/~][^:;,\x00\"'<>|*?$={}#()]*/[^:;,\x00\"'<>|*?$={}#()]*"
                             r"\.[A-Za-z]\w{0,9})(?::[\d:\-\u2013 ]*)?\s*$")


def _roots(paths):
    """Absolute roots with `/` separators, longest first; anything else (`unknown`, a sentence) is dropped."""
    out = set()
    for p in paths:
        p = (p or "").replace("\\", "/").rstrip("/")
        if len(p) > 1 and (p.startswith("/") or DRIVE_RE.match(p)):
            out.add(p)
    return sorted(out, key=lambda r: (-len(r), r))


def _cut_roots(text, repos, worktrees):
    """`text` with every known worktree and repo root replaced by MARK. A worktree lies inside its repo, so it goes first."""
    for r in repos:
        text = re.sub(LEFT + re.escape(r) + r"/\.claude/worktrees/[^/\s]+/", MARK, text)
    for r in list(worktrees) + list(repos):
        text = re.sub(LEFT + re.escape(r) + "/", MARK, text)
    return text


def _chunks(text):
    """[(piece, is_comment)] in order. A `(` after a space opens a comment; one inside a word belongs to the path."""
    out, buf, stack = [], [], []

    def flush():
        if buf:
            out.append(("".join(buf), "comment" in stack))
            del buf[:]

    for i, ch in enumerate(text):
        if ch == "(":
            if i == 0 or text[i - 1].isspace() or text[i - 1] in ",;":
                flush()
                stack.append("comment")
                continue
            stack.append("word")
        elif ch == ")" and stack:
            if stack[-1] == "comment":
                flush()
                stack.pop()
                continue
            stack.pop()
        buf.append(ch)
    flush()
    return out


def _foreign_worktree(path, names):
    """The repo part of an absolute path into a worktree no known root covers, when it names this repo; else None."""
    m = ABS_WORKTREE_RE.match(path)
    if not m:
        return None
    for seg in m.group(1).lower().split("/"):
        if any(seg == n or seg.startswith((n + "-", n + ".")) for n in names):
            return m.group(2)
    return None


def _finish(word, marked, names):
    """One candidate word as a repo-relative path, or None."""
    path = re.sub(r"/{2,}", "/", word).rstrip("/")
    if not marked and (path.startswith("/") or DRIVE_RE.match(path)):
        path = _foreign_worktree(path, names)
        if path is None:
            return None
        marked = True
    while path.startswith("./"):
        path = path[2:]
    cut = REL_WORKTREE_RE.sub("", path)
    if cut != path:
        path, marked = cut, True
    parts = path.split("/")
    if not path or ".." in parts or path.startswith(("/", "~", "-")) or not re.search(r"\w", path):
        return None
    if not marked and len(parts) == 1 and not EXT_RE.search(path):
        return None
    return path


def _marked_word(rest):
    """(path text, its length) right after a cut root: the word, or up to the file name when a folder holds a space."""
    m = MARKED_RE.match(rest)
    if not m or rest[m.end():m.end() + 1] in ("*", "?"):
        return None, m.end() if m else 0
    if not EXT_RE.search(m.group(0).rstrip(".")):
        wide = SPACED_RE.match(rest)
        if wide and wide.end() > m.end() and not PROSE_RE.search(wide.group(0)):
            return wide.group(0), wide.end()
    return m.group(0).rstrip(".)]"), m.end()


def _plain_word(word):
    """A word of a `file:` value without its line numbers and punctuation, or None when it is code or a pattern."""
    if "](" in word:                                        # a Markdown link
        word = word.split("](")[0].lstrip("[")
    if word.startswith("**"):
        word = word[2:]
    if word.endswith("**"):
        word = word[:-2]
    word = word.strip("\"'")
    drive = word[:2] if DRIVE_RE.match(word) else ""
    word = drive + re.split(r"[:#]", word[len(drive):], maxsplit=1)[0]
    word = word.rstrip(".!\u2026\"'")
    if word.endswith("]") and "[" not in word:
        word = word[:-1]
    if word.startswith("[") and "]" not in word:
        word = word[1:]
    return None if any(c in word for c in NOT_IN_PATH) else word


def repo_paths(value, repos, worktrees=()):
    """The repo-relative `/` paths a hand-written `file:` value (or a plan's `files:` line) names, in order. `repos` and
    `worktrees` are the roots that are cut off absolute paths. What cannot be read gives no path."""
    repos, worktrees = _roots(repos), _roots(worktrees)
    names = set(r.rsplit("/", 1)[-1].lower() for r in repos)
    text = (value or "").replace(MARK, "").replace("`", "").replace("\\", "/")
    text = re.sub(LEFT + r"~/", lambda m: user_home().replace("\\", "/").rstrip("/") + "/", text)
    text = PLACEHOLDER_ROOT_RE.sub("", _cut_roots(text, repos, worktrees))
    out = []

    def keep(path):
        if path and path not in out:
            out.append(path)

    start = True                        # the next word starts an entry, where a bare file name counts
    for chunk, comment in _chunks(text):
        for n, entry in enumerate(ENTRY_SPLIT_RE.split(chunk)):
            if n and not comment:
                start = True
            pos, skip = 0, False
            whole = SPACED_ENTRY_RE.match(entry) if start and not comment else None
            if whole and " " in whole.group(1) and not PROSE_RE.search(whole.group(1)):
                first = whole.group(1).split()[0]
                if "/" in first and not EXT_RE.search(first):      # the space cuts a folder's name, not two paths
                    keep(_finish(whole.group(1), False, names))
                    start = False
                    continue
            while True:
                m = re.compile(r"\S+").search(entry, pos)
                if not m:
                    break
                pos = m.end()
                token = m.group(0)
                if MARK in token:
                    at = m.start() + token.index(MARK) + 1
                    word, length = _marked_word(entry[at:])
                    pos = max(at + length, at)
                    if word and not skip:
                        keep(_finish(word, True, names))
                    start = False
                    continue
                filler = token.endswith(":") or token.lower() in FILLERS
                word = _plain_word(token)
                if word and not skip:
                    path = _finish(word, False, names)
                    if path and ("/" in path or "/" in word or (start and not comment)):
                        keep(path)
                    elif not path and start and (word.startswith("/") or DRIVE_RE.match(word)):
                        skip = True     # somewhere else's file: what follows in this entry may be the rest of its path
                if not filler and not comment:
                    start = False
    return out


def arg_path(value, repos, worktrees=()):
    """A path given on the command line (relative to the repo, or absolute) as a repo-relative `/` path, else None."""
    text = re.sub(r":\d[\d\-:, ]*$", "", value.strip()).replace("\\", "/")
    if text.startswith("~/"):
        text = expanduser(text).replace("\\", "/")
    if text.startswith("/") or DRIVE_RE.match(text):
        repos, worktrees = _roots(repos), _roots(worktrees)
        for form in (text, os.path.realpath(text).replace("\\", "/")):
            cut = _cut_roots(form, repos, worktrees)
            if cut.startswith(MARK):
                text = cut[1:]
                break
        else:
            return None
    text = posixpath.normpath(text) if text else ""
    return None if text in ("", ".", "..") or text.startswith("../") else text


# -- renames -------------------------------------------------------------------------------------

def renames(repo):
    """{old path: new path} of the repo's history, the newest rename of each old path. {} on any git failure."""
    out = {}
    if not repo or not os.path.isdir(repo):
        return out
    try:
        res = merge.git(repo, "log", "-M", "--diff-filter=R", "--name-status", "--no-show-signature", "-z", "--format=")
    except (OSError, OrchError, ValueError):
        return out
    if not res.ok:
        return out
    parts = res.out.split("\0")
    i = 0
    while i + 2 < len(parts):
        if re.match(r"^R\d*$", parts[i].strip()):
            out.setdefault(parts[i + 1], parts[i + 2])
            i += 3
        else:
            i += 1
    return out


def present_path(path, moved):
    """Where a file at `path` is now, following at most RENAME_HOPS renames and stopping on a cycle."""
    seen, cur = {path}, path
    for _ in range(RENAME_HOPS):
        nxt = moved.get(cur)
        if nxt is None or nxt in seen:
            break
        seen.add(nxt)
        cur = nxt
    return cur


# -- text ----------------------------------------------------------------------------------------

def one_line(text, width=SUMMARY_CHARS):
    text = (text or "").encode("utf-8", "replace").decode("utf-8")
    text = " ".join(dashboard.CTRL_RE.sub(" ", text).split())
    return text if len(text) <= width else text[:width - 1].rstrip() + "\u2026"


def names_file(text, rel):
    """True when `text` names the repo path `rel`: the path itself, or a file name of 6 characters or more that no
    other folder is written in front of."""
    if re.search(r"(?<![\w.\-])" + re.escape(rel) + r"(?![\w/\-]|\.\w)", text):
        return True
    base = rel.rsplit("/", 1)[-1]
    if len(base) < 6 or "." not in base:
        return False
    for m in re.finditer(r"[\w.\-/]*" + re.escape(base) + r"(?![\w/\-]|\.\w)", text):
        token = m.group(0)
        while token.startswith("./"):
            token = token[2:]
        if token.rsplit("/", 1)[-1] == base and ("/" + rel).endswith("/" + token.lstrip("/")):
            return True
    return False


def decision_title(entry, did):
    """The title of a `- **D<n> Title** — …` or `### D<n> — Title` entry; with none, its first sentence."""
    lead = r"^(?:-|###)\s+(?:\*\*\s*)?%s(?!\d)['\u2032]*\s*(?:\([^)]*\))?\s*[\u2014\u2013:.\-]*\s*" % did
    flat = " ".join(entry.split())
    bold = re.match(r"^-\s+\*\*(.*?)\*\*", flat)
    title = ""
    if bold:
        title = re.sub(lead, "", "- " + bold.group(1), flags=re.I)
    elif entry.startswith("###"):
        title = re.sub(lead, "", entry.split("\n", 1)[0], flags=re.I)
    if not title.strip():
        rest = re.sub(lead, "", flat, flags=re.I).replace("**", "")
        rest = re.sub(r"^[\s\u2014\u2013:.\-]+", "", rest)
        title = re.split(r"(?<=\w)\.\s| \u2014 ", rest, maxsplit=1)[0]
    return one_line(title.rstrip(" .:"))


# -- citing --------------------------------------------------------------------------------------

def _in_folder(folder, ident):
    """True when the plan (a `D<n>`) or the review file (`F<n>`, security `S<n>`) of `folder` has `ident`."""
    from . import views  # here: views imports brief, which imports this module
    if ident.startswith("D"):
        path = os.path.join(folder, "plan.md")
        return os.path.isfile(path) and any(d == ident for _, d, _ in views.decision_entries(pl.parse_file(path)))
    name, security = REVIEW_FILES[1] if ident.startswith("S") else REVIEW_FILES[0]
    path = os.path.join(folder, name)
    return os.path.isfile(path) and fd.parse(path, security, lenient_heads=True).get(ident) is not None


def map_ref(ref, root):
    """`map/<project>/<slug>[/<mNN-name>][/<id>]` checked against the files, in its full form. A task that is not in
    `<project>` is looked for in the other folders of that name. Raises for anything that does not exist."""
    m = MAP_ID_RE.match(ref or "")
    if not m:
        raise OrchError("a map id is map/<project>/<slug>[/<mNN-name>][/<id>] (id: F<n>, S<n> or D<n>), got %r" % ref, 1)
    project, slug, milestone, ident = m.groups()
    others = [p for p in family(root, project) if p != project]
    for folder_name in [project] + others:
        task_dir = os.path.join(root, folder_name, slug)
        if not os.path.isfile(os.path.join(task_dir, "status.md")):
            continue
        folder, name = task_dir, None
        if milestone:
            hits = [d for d in dashboard.real_dirs(task_dir) if MILESTONE_RE.match(d)
                    and (d == milestone or d.split("-", 1)[0] == milestone)]
            if len(hits) != 1:
                continue
            name = hits[0]
            folder = os.path.join(task_dir, name)
        if ident and not _in_folder(folder, ident):
            continue
        return "/".join(p for p in ("map", folder_name, slug, name, ident) if p)
    raise OrchError("%s: no such task or finding in the record" % ref, 1)


# -- the record ----------------------------------------------------------------------------------

def family(root, *names):
    """The tasks folders under `root` that go by one of `names`, with or without the 4-hex suffix."""
    bases = set(FOLDER_HEX_RE.sub("", n) for n in names if n)
    return [d for d in dashboard.real_dirs(root) if FOLDER_HEX_RE.sub("", d) in bases]


def status_repo(task_dir):
    """The existing folder a status.md `repo:` line names, or None. Old files add `, main at …` after the path."""
    value = status_repo_path(os.path.join(task_dir, "status.md"))
    if not value:
        return None
    for text in (value, value.split(", ")[0]):
        text = expanduser(text.strip())
        if os.path.isabs(text) and os.path.isdir(text):
            return text
    return value.split(", ")[0].strip()


def _key(path):
    return os.path.normcase(os.path.realpath(path))


class Source(object):
    """One folder whose review files and plan may be read: a finished task, a milestone of one, or an earlier milestone
    of the asker's own program (end = infinity: newer than every finished task)."""

    def __init__(self, slug, folder, label, ms, end, repos, worktrees):
        self.slug, self.folder, self.label, self.ms, self.end = slug, folder, label, ms, end
        self.project = os.path.basename(os.path.dirname(os.path.dirname(folder) if label else folder))
        self.repos, self.worktrees = repos, worktrees

    @property
    def ref(self):
        return "%s/%s" % (self.slug, self.label) if self.label else self.slug

    @property
    def order(self):
        """Newest first: the end time, then, among the own program's milestones, the later one."""
        return (-self.end, -self.ms if self.end == float("inf") else 0)


class Reader(object):
    """The record of one project: `repo_dir` is its tasks folder, `repo_path` its checkout (or None). `near` looks
    for other folders of the same checkout only among those of the same name, so no other project is read."""

    def __init__(self, repo_dir, repo_path, near=False):
        self.near = near
        self.repo_dir = os.path.normpath(repo_dir)
        self.repo_path = repo_path if repo_path and repo_path != "unknown" else None
        self._moved = None
        self._tasks = None

    @property
    def moved(self):
        if self._moved is None:
            self._moved = renames(self.repo_path)
        return self._moved

    def _roots_of(self, *values):
        out = []
        for v in values:
            if v and os.path.isabs(v):
                out.extend((v, os.path.realpath(v)))
        return out

    def tasks(self):
        """[(slug, dir, own_folder, repo, worktree)] of this project: the tasks of its tasks folder, and any other whose
        status `repo:` is the same real folder."""
        if self._tasks is None:
            self._tasks = []
            here = _key(self.repo_dir)
            want = _key(self.repo_path) if self.repo_path else None
            for slug, task_dir in self._candidates():
                try:
                    own_folder = _key(os.path.dirname(task_dir)) == here
                    repo = status_repo(task_dir)
                    if not own_folder and not (want and repo and os.path.isabs(repo) and _key(repo) == want):
                        continue
                    with open(os.path.join(task_dir, "status.md"), encoding="utf-8", errors="replace") as fh:
                        text = fh.read()
                    m = re.search(r"^- worktree:[ \t]*(.*)$", text, re.M)
                    worktree = st.clean_value("worktree", m.group(1)).value if m else None
                except Exception:
                    continue
                self._tasks.append((slug, task_dir, own_folder, repo, worktree))
        return self._tasks

    def _candidates(self):
        """[(slug, dir)] of the tasks that may belong to this project."""
        root = os.path.dirname(self.repo_dir)
        if not self.near:
            return [(slug, task_dir) for _, slug, task_dir in dashboard.task_dirs(root)]
        base = os.path.basename(self.repo_path.rstrip("/\\")) if self.repo_path else None
        out = []
        for folder in family(root, os.path.basename(self.repo_dir), base):
            for slug in dashboard.real_dirs(os.path.join(root, folder)):
                task_dir = os.path.join(root, folder, slug)
                if dashboard.stat_regular(os.path.join(task_dir, "status.md")):
                    out.append((slug, task_dir))
        return out

    def sources(self, before=None, own_slug=None, own_ms=None):
        """The folders D3 allows: finished, not abandoned tasks that ended before `before` (epoch; None: all), and, of
        the asker's own program (`own_slug` in this tasks folder), the milestones below `own_ms`."""
        out = []
        for slug, task_dir, own_folder, repo, worktree in self.tasks():
            own = own_folder and slug == own_slug
            try:
                if own:
                    end = float("inf")
                    if own_ms is None:
                        continue
                else:
                    facts = prune.task_facts(os.path.basename(os.path.dirname(task_dir)), slug, task_dir)
                    closed = prune._journal_end(task_dir)
                    if (facts["state"] not in prune.finished_states() or facts["state"] == "abandoned"
                            or (closed and closed[0] == "abandoned")):
                        continue
                    end = facts["end"]
                    if before is not None and (end is None or end >= before):
                        continue
                    end = end or 0.0
                repos = self._roots_of(repo, self.repo_path)
                worktrees = self._roots_of(worktree)
                if not own:
                    out.append(Source(slug, task_dir, "", 0, end, repos, worktrees))
                for name in dashboard.real_dirs(task_dir):
                    m = MILESTONE_RE.match(name)
                    if not m or (own and int(m.group(1)) >= own_ms):
                        continue
                    out.append(Source(slug, os.path.join(task_dir, name), name.split("-", 1)[0], int(m.group(1)), end,
                                      repos, worktrees))
            except Exception:
                continue
        return out

    def _match(self, paths, files):
        """The first of `files` that one of `paths` is, under its own name or its present one."""
        for p in paths:
            if p in files:
                return p
            now = present_path(p, self.moved)
            if now in files:
                return now
        return None

    def bugs(self, files, before=None, own_slug=None, own_ms=None, cap=BUG_CAP, per_file=PER_FILE, skip=None):
        """`skip(bug)` drops one before the caps count it."""
        files = list(files)
        found = []
        if not files:
            return found
        for src in self.sources(before, own_slug, own_ms):
            for name, security in REVIEW_FILES:
                path = os.path.join(src.folder, name)
                if not os.path.exists(path):
                    continue
                try:
                    for f in fd.parse(path, security).findings:
                        if f.state == "disputed":
                            continue
                        paths = repo_paths(f.file, src.repos, src.worktrees)
                        file = self._match(paths, files)
                        if file is None:
                            continue
                        if f.severity in MINOR and all(p.lower().endswith(".md") for p in paths):
                            continue
                        resolved = f.resolution and not fd.PLACEHOLDER_RE.match(f.resolution)
                        found.append((src.order + (-RANK.get(f.severity, 0), f.number, -src.ms, src.slug), {
                            "project": src.project, "file": file, "severity": f.severity or "severity-unknown",
                            "fixed": bool(f.state == "closed" or resolved), "slug": src.slug, "milestone": src.label,
                            "ref": src.ref, "id": f.id, "summary": one_line(f.summary)}))
                except Exception:
                    continue
        out, used = [], {}
        for _, bug in sorted(found, key=lambda x: x[0]):
            if len(out) >= cap:
                break
            if used.get(bug["file"], 0) >= per_file or (skip and skip(bug)):
                continue
            used[bug["file"]] = used.get(bug["file"], 0) + 1
            out.append(bug)
        return out

    def _aliases(self, files):
        """{file: [file and its earlier names]}."""
        out = dict((f, [f]) for f in files)
        for old in self.moved:
            now = present_path(old, self.moved)
            if now in out and old != now:
                out[now].append(old)
        return out

    def _plan(self, src):
        path = os.path.join(src.folder, "plan.md")
        return pl.parse_file(path) if os.path.isfile(path) else None

    def _step_paths(self, src, step):
        out = []
        for name in ("files", "context"):
            for line in (step.field_text(name) or "").split("\n"):
                out.extend(p for p in repo_paths(line, src.repos, src.worktrees) if p not in out)
        return out

    def decisions(self, files, before=None, own_slug=None, own_ms=None, cap=DECISION_CAP, skip=None):
        """Decisions of earlier plans whose text names one of `files`, or that a step with at most FEW_FILES files, one
        of them among `files`, cites. The named ones first, then newest task first. `skip(decision)` drops one."""
        from . import views  # here: views imports brief, which may import this module
        files = list(files)
        found = []
        if not files:
            return found
        aliases = self._aliases(files)
        for src in self.sources(before, own_slug, own_ms):
            try:
                plan = self._plan(src)
                if plan is None:
                    continue
                texts = {}
                for _, did, text in views.decision_entries(plan):
                    texts.setdefault(did, []).append(text)
                if not texts:
                    continue
                cited = {}
                for step in plan.binding_blocks():
                    paths = self._step_paths(src, step)
                    if len(paths) > FEW_FILES:
                        continue
                    file = self._match(paths, files)
                    if file is None:
                        continue
                    for did in re.findall(r"(?<![\w\-])D\d+(?![\w])", step.text()):
                        cited.setdefault(did, file)
                for did, entries in texts.items():
                    named = next((f for f in files if any(names_file(t, a) for t in entries for a in aliases[f])), None)
                    file = named or cited.get(did)
                    if file is None:
                        continue
                    text = re.sub(r"^(?:-|###)\s+", "", entries[-1]).replace("**", "")
                    text = re.sub(r"^%s(?!\d)\s*(?:\([^)]*\))?\s*[\u2014\u2013:.\-]*\s*" % did, "", text, flags=re.I)
                    number = int(did[1:])
                    found.append(((0 if named else 1,) + src.order + (-src.ms, -number, src.slug), {
                        "project": src.project, "file": file, "id": did, "slug": src.slug, "milestone": src.label,
                        "ref": src.ref,
                        "title": decision_title(entries[-1], did), "text": one_line(text)}))
            except Exception:
                continue
        return [d for _, d in sorted(found, key=lambda x: x[0]) if not (skip and skip(d))][:cap]

    def tasks_naming(self, files, before=None, own_slug=None, cap=CMD_TASKS):
        """[(project, slug, end)] of the newest finished tasks whose plan names one of `files` (a step's `files:` or `context:`,
        or the full path anywhere in the plan)."""
        files = list(files)
        if not files:
            return []
        aliases = self._aliases(files)
        wanted = [a for names in aliases.values() for a in names]
        hits = {}
        for src in self.sources(before):
            task_dir = os.path.dirname(src.folder) if src.label else src.folder
            if src.slug == own_slug or task_dir in hits:
                continue
            try:
                plan = self._plan(src)
                if plan is None:
                    continue
                if any(re.search(r"(?<![\w.\-])" + re.escape(a) + r"(?![\w/\-]|\.\w)", plan.text) for a in wanted) or any(
                        self._match(self._step_paths(src, step), files) for step in plan.binding_blocks()):
                    hits[task_dir] = (src.project, src.slug, src.end)
            except Exception:
                continue
        return sorted(hits.values(), key=lambda h: (-h[2], h[1]))[:cap]


def bugs_for(repo_dir, repo_path, files, before, own_slug=None, own_ms=None):
    """The bugs earlier tasks' reviews found in `files` (repo-relative, `/`), in display order. Pure reads."""
    return Reader(repo_dir, repo_path).bugs(files, before, own_slug, own_ms)


def decisions_for(repo_dir, repo_path, files, before, own_slug=None, own_ms=None):
    """The decisions of earlier plans about `files`, in display order. Pure reads."""
    return Reader(repo_dir, repo_path).decisions(files, before, own_slug, own_ms)


def bug_line(bug):
    return "- %s: %s, %s (%s %s): %s" % (bug["file"], bug["severity"], "fixed" if bug["fixed"] else "not confirmed fixed",
                                        bug["ref"], bug["id"], bug["summary"])


def decision_line(dec):
    return "- %s: %s (%s): %s" % (dec["file"], dec["id"], dec["ref"], dec["text"])


# -- every project -------------------------------------------------------------------------------

def _read(path):
    try:
        with open(path, encoding="utf-8", errors="replace") as fh:
            return fh.read()
    except OSError:
        return ""


def day(end):
    return time.strftime("%Y-%m-%d", time.gmtime(end)) if end else "date unknown"


MENTION_RE = re.compile(r"(?:(?<![\w/.\-])|(?<=orch-data/tasks/)|(?<=orchestrations/))([A-Za-z0-9._\-]+)/"
                        r"([A-Za-z0-9._\-]*[A-Za-z0-9_\-])")


class Task(object):
    """One task folder of any project, with what search and its page need. Each part is read once, when first asked."""

    def __init__(self, project, slug, path):
        self.project, self.slug, self.path = project, slug, path
        self._memo = {}

    @property
    def name(self):
        return "%s/%s" % (self.project, self.slug)

    def _once(self, key, make):
        if key not in self._memo:
            self._memo[key] = make()
        return self._memo[key]

    def facts(self):
        """(state word, end epoch or None, finished)."""
        def make():
            facts = prune.task_facts(self.project, self.slug, self.path)
            closed = prune._journal_end(self.path)
            state = facts["state"]
            finished = state in prune.finished_states()
            if finished and closed and closed[0] == "abandoned":
                state = "abandoned"
            return state, facts["end"], finished
        return self._once("facts", make)

    def repo(self):
        return self._once("repo", lambda: status_repo(self.path))

    def key(self):
        """The task's checkout as a comparable path, or None."""
        repo = self.repo()
        return _key(repo) if repo and os.path.isabs(repo) else None

    def folders(self):
        """[(label, folder)]: the task folder itself (label ""), then its milestones in order."""
        def make():
            out = [("", self.path)]
            for name in dashboard.real_dirs(self.path):
                if MILESTONE_RE.match(name):
                    out.append((name.split("-", 1)[0], os.path.join(self.path, name)))
            return out
        return self._once("folders", make)

    def plans(self):
        """[(label, folder, Plan)] of every plan.md that can be read."""
        def make():
            out = []
            for label, folder in self.folders():
                path = os.path.join(folder, "plan.md")
                try:
                    if os.path.isfile(path):
                        out.append((label, folder, pl.parse_file(path)))
                except Exception:
                    continue
            return out
        return self._once("plans", make)

    def roadmap(self):
        return self._once("roadmap", lambda: _read(os.path.join(self.path, "roadmap.md")))

    def request(self):
        def make():
            for rec in flow.read_journal(self.path):
                if flow.kind_of(rec) == "task_start" and isinstance(rec.get("request"), str):
                    return rec["request"]
            return ""
        return self._once("request", make)

    def title(self):
        """The roadmap's or plan's own title when it says more than the slug, else the request."""
        def make():
            texts = [self.roadmap()] + [plan.text for _, _, plan in self.plans()[:1]]
            for text in texts:
                m = re.search(r"^#[ \t]+(.*)$", text, re.M)
                title = re.sub(r"^(?:plan|roadmap)\s*[:\u2014\u2013-]\s*", "", m.group(1).strip(), flags=re.I) if m else ""
                if title and title.lower() != self.slug.lower() and not title.startswith("<"):
                    return one_line(title, 100)
            return one_line(self.request(), 100) or self.slug
        return self._once("title", make)

    def findings(self):
        """[(label, Finding)] of every review file, disputed ones included."""
        def make():
            out = []
            for label, folder in self.folders():
                for name, security in REVIEW_FILES:
                    path = os.path.join(folder, name)
                    try:
                        if os.path.isfile(path):
                            out.extend((label, f) for f in fd.parse(path, security).findings)
                    except Exception:
                        continue
            return out
        return self._once("findings", make)

    def decisions(self):
        """[(label, id, title)], each id of a plan once, under its latest text."""
        def make():
            from . import views  # here: views imports brief, which imports this module
            out = []
            for label, _, plan in self.plans():
                latest = {}
                try:
                    for _, did, text in views.decision_entries(plan):
                        latest[did] = text
                except Exception:
                    continue
                out.extend((label, did, decision_title(text, did)) for did, text in latest.items())
            return out
        return self._once("decisions", make)

    def roots(self):
        repo = self.repo()
        repos = [repo, os.path.realpath(repo)] if repo and os.path.isabs(repo) else []
        value = re.search(r"^- worktree:[ \t]*(.*)$", _read(os.path.join(self.path, "status.md")), re.M)
        tree = st.clean_value("worktree", value.group(1)).value if value else ""
        return repos, [tree, os.path.realpath(tree)] if os.path.isabs(tree) else []

    def steps(self):
        """[(label, Step, [repo paths of its `files:`], [of its `context:`])] of every plan."""
        def make():
            repos, trees = self.roots()
            out = []
            for label, _, plan in self.plans():
                try:
                    for step in plan.binding_blocks():
                        named = []
                        for field in ("files", "context"):
                            found = []
                            for line in (step.field_text(field) or "").split("\n"):
                                found.extend(p for p in repo_paths(line, repos, trees) if p not in found)
                            named.append(found)
                        out.append((label, step, named[0], named[1]))
                except Exception:
                    continue
            return out
        return self._once("steps", make)

    def mentions(self):
        """{(project, slug)} this task's plans, roadmap and notes write as `<project>/<slug>`."""
        def make():
            texts = [self.roadmap()] + [plan.text for _, _, plan in self.plans()]
            texts += [_read(os.path.join(folder, "notes.md")) for _, folder in self.folders()]
            return set(m.groups() for text in texts for m in MENTION_RE.finditer(text))
        return self._once("mentions", make)


class Index(object):
    """Every task of every project under the tasks root."""

    def __init__(self, root):
        self.root = root
        self.tasks = [Task(p, slug, path) for p, slug, path in dashboard.task_dirs(root)]
        self.by_name = dict(((t.project, t.slug), t) for t in self.tasks)
        self._moved = {}

    def moved(self, repo):
        if repo not in self._moved:
            self._moved[repo] = renames(repo)
        return self._moved[repo]

    def project(self, task):
        """The tasks of `task`'s project: its tasks folder, and any other with the same checkout."""
        key = task.key()
        return [t for t in self.tasks if t.project == task.project or (key and t.key() == key)]

    def files_of(self, task, repo):
        """The files the task's plans name, under their present names."""
        moved = self.moved(repo)
        return set(present_path(p, moved) for _, _, files, context in task.steps() for p in files + context)

    def links(self, task):
        """([(other task, [shared files])], [(other task, how)]): the newest LINK_TASKS of the project that share a file,
        files that over COMMON_SHARE of its tasks name left out; and every task of any project named here or naming it."""
        others = self.project(task)
        repo = task.repo()
        files = dict((t.name, self.files_of(t, repo)) for t in others)
        count = Counter(f for t in others for f in files[t.name])
        limit = COMMON_SHARE * len([t for t in others if files[t.name]])
        mine = set(f for f in files.get(task.name, ()) if count[f] <= limit)
        shared = [(t, sorted(mine & files[t.name])) for t in others if t is not task and mine & files[t.name]]
        shared.sort(key=lambda x: (-(x[0].facts()[1] or 0), x[0].name))
        named = []
        for t in self.tasks:
            if t is task:
                continue
            here, there = (t.project, t.slug) in task.mentions(), (task.project, task.slug) in t.mentions()
            if here or there:
                named.append((t, "named here" if here and not there else "names this task" if there and not here
                              else "each names the other"))
        named.sort(key=lambda x: (-(x[0].facts()[1] or 0), x[0].name))
        return shared[:LINK_TASKS], named


# -- a task page ---------------------------------------------------------------------------------

def _link(label, base, target):
    rel = os.path.relpath(target, base).replace(os.sep, "/")
    return "[%s](%s)" % (label, quote(rel, safe="/.-_~"))


def _task_link(task, base):
    """A link to a task's page; a task still running has none, so to its status."""
    page = "map.md" if task.facts()[2] else "status.md"
    return _link(task.name, base, os.path.join(task.path, page))


def _capped(lines, limit):
    if len(lines) <= limit:
        return lines
    return lines[:limit - 1] + ["- \u2026 %d more lines in the record" % (len(lines) - limit + 1)]


def _bug_lines(index, task):
    moved = index.moved(task.repo())
    repos, trees = task.roots()
    files = {}
    for label, f in task.findings():
        if f.state == "disputed":
            continue
        paths = repo_paths(f.file, repos, trees)
        file = present_path(paths[0], moved) if paths else "(no file)"
        resolved = f.resolution and not fd.PLACEHOLDER_RE.match(f.resolution)
        fixed = "fixed" if f.state == "closed" or resolved else "not confirmed fixed"
        files.setdefault(file, []).append((-RANK.get(f.severity, 0), "- %s, %s (%s%s): %s" % (
            f.severity or "severity-unknown", fixed, label + " " if label else "", f.id, one_line(f.summary))))
    out = []
    for file, rows in sorted(files.items(), key=lambda x: (min(r[0] for r in x[1]), x[0])):
        out.append("### %s" % one_line(file, 200))
        out.extend(line for _, line in sorted(rows, key=lambda r: r[0]))
    return out


def page(index, task):
    """The page of one task as text, at most PAGE_LINES lines; links are relative to the task folder."""
    state, end, _ = task.facts()
    steps = []
    for label, step, files, _ in task.steps():
        more = " (+%d more)" % (len(files) - 4) if len(files) > 4 else ""
        tail = " \u2014 %s%s" % (", ".join("`%s`" % f for f in files[:4]), more) if files else ""
        steps.append("- %s%s. %s%s" % (label + " " if label else "", step.id, one_line(step.title, 100), tail))
    decisions = ["- %s%s %s" % (label + " " if label else "", did, title) for label, did, title in task.decisions()]
    shared, named = index.links(task)
    linked = []
    for other, files in shared:
        more = " (+%d more)" % (len(files) - LINK_FILES) if len(files) > LINK_FILES else ""
        linked.append("- %s \u2014 shares %s%s" % (_task_link(other, task.path), ", ".join(files[:LINK_FILES]), more))
    linked += _capped(["- %s \u2014 %s" % (_task_link(other, task.path), how) for other, how in named], PAGE_NAMED)
    record = []
    for label, folder in task.folders():
        for name in ("roadmap.md", "plan.md", "review.md", "security-review.md"):
            if os.path.isfile(os.path.join(folder, name)):
                record.append("- " + _link("%s/%s" % (label, name) if label else name, task.path, os.path.join(folder, name)))

    head = ["# %s \u2014 %s" % (task.name, task.title()), "",
            "- outcome: %s, %s" % (state, day(end)), "- folder: %s" % tilde(task.path)]

    def block(title, lines):
        return ["", "## " + title, ""] + lines if lines else []

    top = block("Request", [one_line(task.request(), 600)] if task.request() else [])
    top += block("Steps", _capped(steps, PAGE_STEPS)) + block("Decisions", _capped(decisions, PAGE_DECISIONS))
    bottom = block("Linked tasks", linked) + block("Record", _capped(record, 10))
    room = PAGE_LINES - len(head) - len(top) - len(bottom) - 3
    bugs = _bug_lines(index, task)
    return "\n".join(head + top + block("Bugs by file", _capped(bugs, max(room, 5))) + bottom)


# -- search --------------------------------------------------------------------------------------

WORD_RE = re.compile(r"[a-z][a-z0-9-]{2,}")


def words(text):
    """The words of 3 letters or more, lower case, a plural `s` dropped."""
    return [w[:-1] if w.endswith("s") and len(w) > 3 else w for w in WORD_RE.findall((text or "").lower())]


def rank(docs, query):
    """[(score, doc, [matched query words])], best first. `docs` are (doc, titles, body, rest) texts: a title word
    weighs most, a rarer word more, and matching more of the query ranks higher (BM25-like)."""
    counted = [(d, Counter(words(a)), Counter(words(b)), Counter(words(c))) for d, a, b, c in docs]
    seen = Counter()
    for _, a, b, c in counted:
        seen.update(set(a) | set(b) | set(c))
    out = []
    for doc, a, b, c in counted:
        score, hits = 0.0, []
        length = sum(b.values()) + sum(c.values()) + 50
        for w in query:
            tf = 5 * a[w] + 1.5 * b[w] + c[w]
            if tf:
                score += (math.log(1 + len(counted) / (1.0 + seen[w])) * tf * 2.2
                          / (tf + 1.2 * (0.25 + 0.75 * length / 1500)))
                hits.append(w)
        if hits:
            out.append((score * len(hits) / len(query), doc, hits))
    return out


def task_texts(task):
    """(titles, goal-and-summary, decisions-and-findings) of one task, its milestones included."""
    titles = [task.slug.replace("-", " ")]
    body = [task.request()]
    rest = [f.summary for _, f in task.findings()]
    for label, folder in task.folders():
        if label:
            titles.append(os.path.basename(folder).replace("-", " "))
    roadmap = task.roadmap()
    documents = [plan for _, _, plan in task.plans()]
    if roadmap:
        titles += re.findall(r"^#{2,3}[ \t]+(M\d+\b.*)$", roadmap, re.M)
        documents.append(pl.parse_plan(roadmap))
    for plan in documents:
        m = re.search(r"^#[ \t]+.*$", plan.text, re.M)
        titles.append(m.group(0) if m else "")
        for name in ("goal", "summary"):
            sec = plan.find(name)
            if sec:
                body.append(plan.body(sec))
        rest.extend(plan.body(sec) for sec in plan.decision_sections())
    titles.extend(step.title for _, step, _, _ in task.steps())
    return " ".join(titles), "\n".join(body), "\n".join(rest)


def search_tasks(index, query, without=None):
    docs = []
    for task in index.tasks:
        if task.path == without:
            continue
        try:
            docs.append((task,) + task_texts(task))
        except Exception:
            continue
    found = rank(docs, query)
    return sorted(found, key=lambda x: (-x[0], -(x[1].facts()[1] or 0), x[1].name))[:SEARCH_TASKS]


def search_lessons(root, query):
    """The open lessons of every project and the global scope, by title and summary."""
    docs = []
    for label, scope, folder in ls.scope_roots(root):
        try:
            for lesson in ls.open_lessons(folder, scope):
                docs.append((("%s/%s" % (label, lesson.name), lesson), lesson.title or "", lesson.get("summary") or "", ""))
        except Exception:
            continue
    return sorted(rank(docs, query), key=lambda x: (-x[0], x[1][0]))[:SEARCH_LESSONS]


# -- orch map ------------------------------------------------------------------------------------

def log_path():
    return os.path.join(prune._scoped("logs", logs_dir), "map.jsonl")


def log_use(task, verb, query, shown):
    """One line in map.jsonl: what was asked and which tasks and lessons were shown. Never fails the command."""
    if not writes_allowed():
        return
    try:
        line = json.dumps({"ts": now(), "task": task, "verb": verb, "query": query, "shown": shown}, sort_keys=True)
        path = log_path()
        os.makedirs(os.path.dirname(path), exist_ok=True)
        fd_ = os.open(path, os.O_WRONLY | os.O_APPEND | os.O_CREAT | getattr(os, "O_BINARY", 0), 0o600)
        try:
            os.write(fd_, (line + "\n").encode("utf-8"))
        finally:
            os.close(fd_)
    except (OSError, ValueError, OrchError):
        pass


def current_task(ns):
    """The task asking: -t, else the one the cwd and session settle, else None."""
    if getattr(ns, "task_sub", None) or ns.task:
        return cli.get_task(ns)
    try:
        return cli.get_task(ns, infer=True)
    except OrchError:
        return None


def cmd_search(ns):
    spelled = {}                                        # folded word -> as the user typed it
    for typed in re.findall(r"[A-Za-z][A-Za-z0-9-]{2,}", " ".join(ns.words)):
        spelled.setdefault(words(typed)[0], typed.lower())
    query = list(spelled)
    if not query:
        raise OrchError("map search needs a word of 3 letters or more", 1)
    mine = current_task(ns)
    root = orch_root()
    index = Index(root)
    without = next((t.path for t in index.tasks if mine and _key(t.path) == _key(mine)), None)
    tasks = search_tasks(index, query, without)
    lessons = search_lessons(root, query)
    shown = []
    for _, task, hits in tasks:
        state, end, _ = task.facts()
        print("%s (%s, %s)" % (task.name, state, day(end)))
        print("  %s" % task.title())
        print("  matched: %s" % ", ".join(spelled[w] for w in hits))
        titles = [(len(set(words(title)) & set(hits)), "%s %s" % (did, title)) for _, did, title in task.decisions()]
        titles = [t for n, t in sorted(titles, key=lambda x: -x[0]) if n][:2]
        if titles:
            print("  decisions: %s" % "; ".join(titles))
        print("  open: orch map show %s" % task.name)
        shown.append(task.name)
    for _, (lid, lesson), _ in lessons:
        print("lesson %s: %s" % (lid, one_line(lesson.title)))
        print("  %s" % one_line(lesson.get("summary"), 200))
        print("  open: %s" % tilde(lesson.path))
        shown.append("lesson:" + lid)
    if not shown:
        print("no task or lesson matches: %s" % ", ".join(spelled.values()))
    print(PRIVATE_LINE)
    log_use(None if not mine else "%s/%s" % task_names(mine), "search", ns.words, shown)
    return 0


def cmd_show(ns):
    parts = ns.name.split("/")
    index = Index(orch_root())
    task = index.by_name.get(tuple(parts)) if len(parts) == 2 else None
    if task is None:
        raise OrchError("no task %r: `orch map show` takes <project>/<slug>, as `orch map search` prints it" % ns.name, 1)
    print(page(index, task))
    print("")
    print(PRIVATE_LINE)
    return 0


# -- orch map files ------------------------------------------------------------------------------

def cmd_files(ns):
    task_dir = cli.get_task(ns, infer=True)
    status = cli.load_status(task_dir)
    repo = status_repo(task_dir)
    if not repo or not os.path.isabs(repo):
        raise OrchError("no repo: path in %s/status.md" % task_dir, 1)
    worktree = st.clean_value("worktree", status.get("worktree")).value
    roots = [repo, os.path.realpath(repo)]
    trees = [worktree, os.path.realpath(worktree)] if os.path.isabs(worktree) else []
    files = []
    for value in ns.paths:
        rel = arg_path(value, roots, trees)
        if rel is None:
            raise OrchError("%r is not a path inside %s" % (value, repo), 1)
        if rel not in files:
            files.append(rel)
    program, ms = cli.program_info(status)
    reader = Reader(os.path.dirname(task_dir), repo)
    state = st.classify(st.read_text_like_index(cli.status_path(task_dir)), task_dir)
    own = None if state in st.INDEX_TERMINAL else os.path.basename(task_dir)   # a finished task is an earlier one
    own_ms = ms if program else None
    bugs = reader.bugs(files, None, own, own_ms, cap=CMD_BUG_CAP, per_file=CMD_BUG_CAP)
    decisions = reader.decisions(files, None, own, own_ms, cap=CMD_DECISION_CAP)
    tasks = reader.tasks_naming(files, None, own)
    shown = ["%s/%s/%s" % (x["project"], x["ref"], x["id"]) for x in bugs + decisions]
    shown += ["%s/%s" % (project, slug) for project, slug, _ in tasks]
    log_use("%s/%s" % task_names(task_dir), "files", files, shown)
    if cli.tag(ns):
        print("map files%s" % cli.tag(ns))
    if not (bugs or decisions or tasks):
        print("nothing found in earlier tasks for %s" % ", ".join(files))
        return 0
    if bugs:
        print("bugs reviews found (newest task first):")
        for bug in bugs:
            print(bug_line(bug))
    if decisions:
        print("decisions:")
        for dec in decisions:
            print(decision_line(dec))
    if tasks:
        print("finished tasks whose plan names these files:")
        for _, slug, end in tasks:
            print("- %s (%s)" % (slug, day(end)))
    return 0


ACTIONS = {"files": cmd_files, "search": cmd_search, "show": cmd_show}


def cmd_map(ns, extra):
    if ns.action not in ACTIONS:
        raise OrchError("map takes an action: %s" % ", ".join(ACTIONS), 1)
    return ACTIONS[ns.action](ns)


def register(add):
    sp = add("map", cmd_map, "older tasks: `map files PATH...`, `map search WORDS...`, `map show PROJECT/SLUG`")
    actions = sp.add_subparsers(dest="action", metavar="ACTION")

    def action(name, help_text):
        sub = actions.add_parser(name, help=help_text, allow_abbrev=False)
        sub.add_argument("-t", "--task", dest="task_sub", default=cli.argparse.SUPPRESS)
        return sub

    action("files", "bugs, decisions and finished tasks of these files").add_argument(
        "paths", nargs="+", metavar="PATH", help="relative to the repo, or absolute")
    action("search", "the tasks and lessons of every project that match").add_argument("words", nargs="*", metavar="WORD")
    action("show", "the page of one task").add_argument("name", metavar="PROJECT/SLUG")
