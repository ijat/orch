"""plan.md parser (tolerant), the mention matcher the briefs use, and `orch plan-check`.

The parser never raises on text: a plan it cannot recognise is `legacy` (no step blocks) and the brief prints
the whole Steps section instead. Headings inside fenced code are ignored. Blocks are kept as line ranges so
a brief can print them byte for byte. Python 3.9 compatible, standard library only."""
import importlib.util
import os
import re
import subprocess
import sys

from .paths import expanduser, native
from .paths import BIN_DIR, OrchError, decode_text, resolve_task

FENCE_RE = re.compile(r"^\s*(`{3,}|~{3,})(.*)$")
HEAD_RE = re.compile(r"^(#{1,6})[ \t]+(.*?)[ \t]*$")
ID = r"\d+[a-z]?(?![A-Za-z0-9])"
# `Step <id>`, then optionally one `(…)` without nested brackets, then an optional separator and title
STEP_HEAD_RE = re.compile(r"^step\s+(\d+[a-z]?)(?![A-Za-z0-9])\s*(?:\(([^()]*)\)\s*)?(?:[—–:.-]+\s*(.*))?$", re.I)
DECISION_HEAD_RE = re.compile(r"^D\d+(?![A-Za-z0-9_])")     # a `### D<n> — …` heading directly under a revision
# a restated step that leans on text it does not carry; "unchanged" alone says nothing about earlier text
POINTS_BACK_RE = re.compile(
    r"\boriginal\s+(?:step\s+\d|(?:contract|block|done[ -]when)\b)"
    r"|\b(?:as|per)\s+(?:in\s+)?the\s+original(?=\s*(?:[.,;:)]|$|step\b|contract\b|plan\b|block\b))"
    r"|\bunchanged\s+(?:from|since|as|in)\s+(?:in\s+)?(?:the\s+)?(?:original|revision|step\s+\d)"
    r"|\bas\s+(?:in|for)\s+(?:the\s+)?(?:original\s+)?step\s+\d"
    r"|\bas\s+(?:in\s+)?revision\s+\d", re.I | re.M)
REVISION_RE = re.compile(r"^revision\s+(\d+)\b", re.I)
AMEND_RE = re.compile(r"\bamend", re.I)
SEP = r"\s*(?:[,/&–—-]|\band\b|\bor\b)\s*"
LIST = ID + r"(?:" + SEP + r"(?:steps?\s+)?" + ID + r")*"
STEP_REF_RE = re.compile(r"\bsteps?[\s_-]*(" + LIST + r")", re.I)
ID_RE = re.compile(ID, re.I)
FIELD_LINE_RE = re.compile(r"^- ([A-Za-z][A-Za-z -]*?):[ \t]*(.*)$")
KNOWN = ("size", "files", "depends", "context", "do", "contract", "sketch", "guide", "pilot", "visual", "done when",
         "tier", "effort", "tier rationale", "effort rationale", "escalation", "tradeoff", "full-gate")
REQUIRED = ("size", "files", "do", "contract", "done when")
BULLET_RE = re.compile(r"^(?:[-*+]|\d+[.)])[ \t]+")
LITE_OMITTED_RE = re.compile(r"^\s*lite:\s*omitted\b", re.I)
DECISION_RE = re.compile(r"decision|^questions \(decided|\bgate\b")
PATH_TOKEN_RE = re.compile(r"[^\s,;`'\"()<>\[\]{}|]+")
PLACEHOLDER_RE = re.compile(r"^<.*>$")
PLACEHOLDER_TITLE_RE = re.compile(r"^<[^<>]*>$")
WIN_DRIVE_RE = re.compile(r"^[A-Za-z]:[\\/]")


def drive_path(tok):
    """True for a Windows absolute path token (`C:\\x`, `C:/x`) on Windows; never elsewhere (there it is a relative name)."""
    return os.name == "nt" and bool(WIN_DRIVE_RE.match(tok))


def is_placeholder_title(title):
    """True for a step title that is the template's unfilled `<title>`; `<…>` among other text is a real step."""
    return bool(PLACEHOLDER_TITLE_RE.match((title or "").strip()))


def norm_title(title):
    t = re.sub(r"\s*\(.*\)\s*$", "", title.strip().lower()).strip()
    return t


class Sub(object):
    """A `###` block inside a `##` section."""

    def __init__(self, title, start, end):
        self.title, self.start, self.end = title, start, end


def restates(step):
    """True for a revision's `### Step N` block that replaces the step rather than amends it: it carries its
    own `do` and `done when`, and neither its `(…)` suffix nor its title calls it an amendment."""
    return "do" in step.fields and "done when" in step.fields and not AMEND_RE.search(step.suffix + " " + step.title)


def points_back(text):
    """The phrase with which `text` points back to earlier plan text ("as the original step 6"), or None."""
    m = POINTS_BACK_RE.search(text)
    return m.group(0) if m else None


NO_FILE_RE = re.compile(r"^(?:none|n/a|-)(?!\.?[\w/])", re.I)


def named_path(value):
    """The file a `sketch:` or `guide:` value names (its first word), or None for empty, `none`, `n/a` or `-`."""
    value = (value or "").strip()
    if not value or NO_FILE_RE.match(value):
        return None
    return value.split()[0].rstrip(".,;:)").strip("`").rstrip(".,;:)") or None


def looks_like_file(rel):
    """False for a value that is prose ("see Approach"), not a file name."""
    return "/" in rel or bool(re.search(r"\.\w{1,6}$", rel))


def find_named(rel, plan_dir, task_dir=None):
    """(path, found) of a named sketch or guide, for plan-check and the briefs alike: absolute as given; else beside the
    plan, then in the task dir (for a milestone plan also the folder above). Not found: the path beside the plan."""
    full = expanduser(rel)
    if os.path.isabs(full):
        return full, os.path.isfile(full)
    dirs = [plan_dir, task_dir]
    if re.match(r"m\d+-", os.path.basename(plan_dir)):
        dirs.append(os.path.dirname(plan_dir))
    cands = [os.path.join(d, native(rel)) for d in dirs if d]
    hit = next((c for c in cands if os.path.isfile(c)), None)
    return hit or cands[0], hit is not None


class Sec(object):
    """A `##` section: lines[start] is the heading, [start + 1, end) the body."""

    def __init__(self, title, start, end):
        self.title, self.start, self.end = title, start, end
        self.norm = norm_title(title)
        self.subs = []
        m = REVISION_RE.match(title.strip())
        self.rev = int(m.group(1)) if m else None

    @property
    def pre_end(self):
        return self.subs[0].start if self.subs else self.end


class Step(object):
    def __init__(self, sid, title, start, end, heading, plan, suffix=""):
        self.id, self.title, self.start, self.end, self.heading = sid, title, start, end, heading
        self.suffix = suffix
        self.plan = plan
        self.fields = {}      # name -> (first line index, end index exclusive)
        self.order = []

    def field_lines(self, name):
        rng = self.fields.get(name)
        return self.plan.lines[rng[0]:rng[1]] if rng else []

    def field_text(self, name):
        """Value of a field: the rest of its first line plus continuation lines (no `- name:` prefix)."""
        lines = self.field_lines(name)
        if not lines:
            return None
        m = FIELD_LINE_RE.match(lines[0])
        first = m.group(2) if m else lines[0]
        return "\n".join([first] + lines[1:]).strip()

    def text(self):
        return self.plan.block(self.start, self.end)

    def files(self, repo=None):
        """Absolute (or ~/ expanded) paths named in the `files` and `context` fields, in order."""
        out = []
        for name in ("files", "context"):
            for p in path_tokens(self.field_text(name) or "", repo):
                if p not in out:
                    out.append(p)
        return out


class Plan(object):
    def __init__(self, text):
        self.text = text
        self.lines = text.split("\n")
        self.mask = fence_mask(self.lines)
        self.header = {}
        self.sections = []
        self.steps = []           # step blocks of the Steps section(s) (or, with no Steps section, all outside revisions)
        self.rev_steps = []       # (rev number, Step) for `### Step N` blocks inside revisions
        self.extra_steps = []     # first revision block of each id that has no block in the Steps section
        self.replacements = {}    # id -> latest revision block that restates the whole step (see restates())
        self.step_sections = []
        self.legacy = True
        self._parse()

    # -- parsing ---------------------------------------------------------------------------------

    def _heads(self):
        out = []
        for i, l in enumerate(self.lines):
            if self.mask[i]:
                continue
            m = HEAD_RE.match(l)
            if m:
                out.append((i, len(m.group(1)), m.group(2).strip()))
        return out

    def _parse(self):
        n = len(self.lines)
        heads = self._heads()
        l2 = [h for h in heads if h[1] <= 2]
        first2 = next((h[0] for h in l2 if h[1] == 2), n)
        for i in range(first2):
            m = FIELD_LINE_RE.match(self.lines[i]) if not self.mask[i] else None
            if m and m.group(1).strip().lower() not in self.header:
                self.header[m.group(1).strip().lower()] = m.group(2).strip()
        for k, (i, lvl, title) in enumerate(l2):
            if lvl != 2:
                continue
            end = l2[k + 1][0] if k + 1 < len(l2) else n
            sec = Sec(title, i, end)
            self.sections.append(sec)
        l3 = [h for h in heads if h[1] <= 3]
        for sec in self.sections:
            subs = [h for h in l3 if h[1] == 3 and sec.start < h[0] < sec.end]
            for k, (i, _, title) in enumerate(subs):
                end = subs[k + 1][0] if k + 1 < len(subs) else sec.end
                sec.subs.append(Sub(title, i, end))
        self.step_sections = [s for s in self.sections if s.norm.startswith("steps") and s.rev is None]
        for k, (i, lvl, title) in enumerate(l3):
            if lvl != 3:
                continue
            m = STEP_HEAD_RE.match(title)
            if not m:
                continue
            end = l3[k + 1][0] if k + 1 < len(l3) else n
            step = Step(m.group(1), (m.group(3) or "").strip(), i, end, title, self, (m.group(2) or "").strip())
            self._fields(step)
            owner = None
            for sec in self.sections:
                if sec.start < i < sec.end:
                    owner = sec
            if owner is not None and owner.rev is not None:
                self.rev_steps.append((owner.rev, step))
            elif owner in self.step_sections or not self.step_sections:
                self.steps.append(step)
        originals = set(s.id for s in self.steps)
        for _, s in self.rev_steps:
            if s.id not in originals:
                originals.add(s.id)
                self.extra_steps.append(s)
        for _, s in sorted(self.rev_steps, key=lambda r: r[1].start):
            if restates(s):
                self.replacements[s.id] = s
        self.legacy = not self.steps

    def _fields(self, step):
        cur = None
        for i in range(step.start + 1, step.end):
            if not self.mask[i]:
                m = FIELD_LINE_RE.match(self.lines[i])
                if m and m.group(1).strip().lower() in KNOWN:
                    name = m.group(1).strip().lower()
                    if cur:
                        self._close(step, cur, i)
                    cur = [name, i] if name not in step.fields else ["", i]
                    continue
        if cur:
            self._close(step, cur, step.end)

    def _close(self, step, cur, end):
        name, start = cur
        if not name:
            return
        while end > start + 1 and not self.lines[end - 1].strip():
            end -= 1
        step.fields[name] = (start, end)
        step.order.append(name)

    # -- access ----------------------------------------------------------------------------------

    def block(self, a, b):
        """Lines [a, b) as text, trailing blank lines dropped."""
        while b > a and not self.lines[b - 1].strip():
            b -= 1
        return "\n".join(self.lines[a:b])

    def body(self, sec):
        return self.block(sec.start + 1, sec.end).strip("\n")

    def find(self, name):
        """First level-2 section whose normalised title is `name` or starts with it (revisions excluded)."""
        for s in self.sections:
            if s.rev is None and (s.norm == name or s.norm.startswith(name)):
                return s
        return None

    def revisions(self):
        return [s for s in self.sections if s.rev is not None]

    def decision_sections(self):
        return [s for s in self.sections if s.rev is None and DECISION_RE.search(s.norm)]

    def step(self, sid):
        """The binding block of a step: the latest revision that restates it, else its block in the Steps
        section, else the block of the revision that introduced it."""
        if sid in self.replacements:
            return self.replacements[sid]
        for s in self.steps + self.extra_steps:
            if s.id == sid:
                return s
        return None

    def current_steps(self):
        """Every step in plan order, each as its binding block."""
        return [self.step(s.id) for s in self.steps + self.extra_steps]

    def binding_blocks(self):
        """current_steps() with each id once: what plan-check tests."""
        return [self.step(i) for i in dict.fromkeys(self.ids())]

    def amendments(self, sid):
        """(revision number, block) of the revision blocks that add to a step's binding block: those after it."""
        own = self.step(sid)
        return [(n, s) for n, s in self.rev_steps if own is not None and s.id == sid and s.start > own.start]

    def earlier(self, sid):
        """The blocks a step's binding block leans on, newest first: while a block points back, the one it replaced, up
        to the original."""
        first = next((s for s in self.steps + self.extra_steps if s.id == sid), None)
        if first is None:
            return []
        chain = [first] + [s for _, s in sorted(self.rev_steps, key=lambda r: r[1].start)
                           if s.id == sid and s is not first and restates(s)]
        i = chain.index(self.step(sid))
        out = []
        while i and points_back(self.block(chain[i].start + 1, chain[i].end)):
            i -= 1
            out.append(chain[i])
        return out

    def revision_of(self, step):
        """The number of the revision that holds this block, or None for a block of the Steps section."""
        return next((n for n, s in self.rev_steps if s is step), None)

    def real_steps(self):
        """current_steps() without placeholder steps (an unfilled `<title>` block): what counts as progress."""
        return [s for s in self.current_steps() if not is_placeholder_title(s.title)]

    def ids(self):
        return [s.id for s in self.steps + self.extra_steps]

    def step_count(self):
        return len(self.steps) + len(self.extra_steps)

    @property
    def planned_against(self):
        v = self.header.get("planned against", "")
        return "" if not v or PLACEHOLDER_RE.match(v) else v.split()[0].strip("`")

    def is_omitted(self, sec):
        body = self.body(sec).strip() if sec else ""
        return bool(sec) and bool(LITE_OMITTED_RE.match(body))

    def last_step(self):
        return self.steps[-1].id if self.steps else None


def fence_mask(lines):
    mask = [False] * len(lines)
    fence = None
    for i, l in enumerate(lines):
        m = FENCE_RE.match(l)
        if fence is None:
            if m and not (m.group(1)[0] == "`" and "`" in m.group(2)):
                fence = (m.group(1)[0], len(m.group(1)))
                mask[i] = True
        else:
            mask[i] = True
            if m and m.group(1)[0] == fence[0] and len(m.group(1)) >= fence[1] and not m.group(2).strip():
                fence = None
    return mask


def parse_plan(text):
    return Plan(text)


def parse_file(path):
    try:
        with open(path, "rb") as fh:
            raw = fh.read()
    except OSError as exc:
        raise OrchError("cannot read %s: %s" % (path, exc), 1)
    return Plan(decode_text(raw))


# -- step references ----------------------------------------------------------------------------

def _num(sid):
    m = re.match(r"^\d+", sid)
    return int(m.group(0)) if m else None


def expand_refs(text):
    """Step ids named in a reference list ("3", "3, 5 and 6", "3–5"). Returns (singles, ranges)."""
    ids = [(m.start(), m.end(), m.group(0).lower()) for m in ID_RE.finditer(text)]
    singles, ranges = set(), []
    for k, (s, e, sid) in enumerate(ids):
        singles.add(sid)
        if k + 1 < len(ids):
            between = text[e:ids[k + 1][0]]
            if re.match(r"^\s*[–—-]\s*$", between):
                lo, hi = _num(sid), _num(ids[k + 1][2])
                if lo is not None and hi is not None and lo <= hi and hi - lo < 200:
                    ranges.append((lo, hi))
    return singles, ranges


def refs_hit(text, wanted):
    """True when `text` has a `step N` / `steps N–M` reference to one of the step ids in `wanted`."""
    for m in STEP_REF_RE.finditer(text):
        singles, ranges = expand_refs(m.group(1))
        for w in wanted:
            if w in singles:
                return True
            n = _num(w)
            if n is not None and any(lo <= n <= hi for lo, hi in ranges):
                return True
    return False


def parse_depends(value):
    """(ids, ranges) named at the front of a `depends` value; `none`/prose/empty -> ([], [])."""
    if value is None or not value.strip():
        return [], []
    first = re.sub(r"^\s*(?:steps?\s+)?", "", value.strip().splitlines()[0], flags=re.I)
    m = re.match(r"^(" + ID + r"(?:" + SEP + r"(?:steps?\s+)?" + ID + r")*)", first, re.I)
    if not m:
        return [], []
    singles, ranges = expand_refs(m.group(1))
    return sorted(singles), ranges


# -- paths ---------------------------------------------------------------------------------------

def path_tokens(text, repo=None):
    """Path-like tokens of a field value: absolute (or ~/), or relative with a `/` resolved against `repo`."""
    out = []
    for tok in PATH_TOKEN_RE.findall(text):
        tok = tok.rstrip(".:")
        if tok.startswith("~/"):
            tok = expanduser(tok)
        if drive_path(tok):
            out.append(native(tok))
        elif tok.startswith("/"):
            if len(tok) > 1 and ("/" in tok[1:] or "." in tok):
                out.append(tok)
        elif repo and "/" in tok and not tok.startswith(("http:", "https:")) and re.search(r"[A-Za-z0-9]", tok):
            out.append(os.path.join(repo, native(tok)))
    return out


def relative_to(path, root):
    if not root:
        return None
    if os.sep != "/":                    # a Windows path: either separator, the result keeps `/` like a plan's own paths
        path, root = path.replace("\\", "/"), root.replace("\\", "/")
    root = root.rstrip("/")
    if path.startswith(root + "/"):
        return path[len(root) + 1:]
    return None


class Keys(object):
    """What counts as a mention of a set of steps: `step N` references, the steps' file paths (absolute and
    relative to the repo), and basenames of at least 6 characters that contain a dot."""

    def __init__(self, ids, paths, roots=()):
        self.ids = set(i.lower() for i in ids)
        names = set()
        for p in paths:
            p = p.rstrip("/")
            names.add(p)
            for r in roots:
                rel = relative_to(p, r)
                if rel:
                    names.add(rel)
            base = os.path.basename(p)
            if len(base) >= 6 and "." in base:
                names.add(base)
        names = sorted((n for n in names if n), key=lambda n: (-len(n), n))
        self.re = None
        if names:
            self.re = re.compile(r"(?<![\w.~-])(?:" + "|".join(re.escape(n) for n in names) + r")(?![\w-]|\.\w)", re.I)

    def matches(self, text):
        if self.ids and refs_hit(text, self.ids):
            return True
        return bool(self.re and self.re.search(text))


# -- units (paragraphs and top-level bullets) ----------------------------------------------------

def split_units(lines, mask, a, b):
    """[(start, end)] of paragraphs and top-level bullets (with their indented continuation) in lines[a:b]."""
    units = []
    cur = None      # [start, end, kind]
    i = a
    while i < b:
        l = lines[i]
        if mask[i]:
            if cur is None:
                cur = [i, i + 1, "para"]
            else:
                cur[1] = i + 1
            i += 1
            continue
        if not l.strip():
            if cur is not None and cur[2] == "bullet":
                j = i
                while j < b and not lines[j].strip():
                    j += 1
                if j < b and (lines[j][:1] in (" ", "\t") or mask[j]):
                    cur[1] = j
                    i = j
                    continue
            if cur is not None:
                units.append((cur[0], cur[1]))
                cur = None
            i += 1
            continue
        if BULLET_RE.match(l):
            if cur is not None:
                units.append((cur[0], cur[1]))
            cur = [i, i + 1, "bullet"]
        elif cur is None:
            cur = [i, i + 1, "para"]
        elif cur[2] == "bullet" and l[:1] not in (" ", "\t"):
            units.append((cur[0], cur[1]))
            cur = [i, i + 1, "para"]
        else:
            cur[1] = i + 1
        i += 1
    if cur is not None:
        units.append((cur[0], cur[1]))
    return units


LABEL_RE = re.compile(r"(?<![\w])Steps?\s+(" + LIST + r")\s*:", re.I)


def label_segments(text):
    """Split one bullet that carries several `Step N:` labels into one segment per label; else None."""
    marks = [m.start() for m in LABEL_RE.finditer(text)]
    if len(marks) < 2:
        return None
    return [text[marks[k]:marks[k + 1] if k + 1 < len(marks) else len(text)].strip() for k in range(len(marks))]


def filter_region(plan, a, b, keys, keep_paras=False, split_labels=False):
    """Units of lines[a:b] that mention `keys`, as text. With keep_paras, non-bullet paragraphs stay."""
    out = []
    for s, e in split_units(plan.lines, plan.mask, a, b):
        text = plan.block(s, e)
        if not text.strip():
            continue
        is_bullet = bool(BULLET_RE.match(plan.lines[s])) and not plan.mask[s]
        if keep_paras and not is_bullet:
            out.append(text)
            continue
        if split_labels and is_bullet:
            segs = label_segments(text)
            if segs:
                kept = [("- " + re.sub(r"^[-*+]\s+", "", sg)) for sg in segs if keys.matches(sg)]
                out.extend(kept)
                continue
        if keys.matches(text):
            out.append(text)
    return out


def filter_section(plan, sec, keys, keep_paras=False, split_labels=False):
    """Mentioning units of a `##` section, each `###` heading printed once above its kept units."""
    if sec is None:
        return ""
    parts = []
    pre = filter_region(plan, sec.start + 1, sec.pre_end, keys, keep_paras, split_labels)
    if pre:
        parts.append("\n\n".join(pre))
    for sub in sec.subs:
        kept = filter_region(plan, sub.start + 1, sub.end, keys, keep_paras, split_labels)
        if kept:
            parts.append(plan.lines[sub.start] + "\n\n" + "\n\n".join(kept))
    return "\n\n".join(parts)


# -- plan-check ----------------------------------------------------------------------------------

STANDARD_SECTIONS = (("goal", "Goal"), ("findings", "Findings"), ("decisions", "Decisions"), ("approach", "Approach"),
                     ("files", "Files and areas touched"), ("parallelization", "Parallelization"),
                     ("verification", "Verification"), ("risks", "Risks and unknowns"))
SUMMARY_STEP_LINE_RE = re.compile(r"^\s*(?:[-*]\s+)?(\d+[a-z]?)\.\s+\S")
# a `done when` that asks for the whole gate: the orchestrator runs the final gate beside review, not the implementer
GATE_ASK_RE = re.compile(r"\b(?:final|full|whole|entire|project|repo)[- ](?:test[- ])?(?:gate|suite)\b"
                         r"|\bthe gate (?:is |stays |passes|green)|\bgate (?:is |stays )?green\b|\ball tests\b", re.I)


# a whole-suite run written as a command in a backtick span (a step's own targeted tests name a path, package or filter)
_FLAGS = r"(?:\s+-[\w-]+)*"
SUITE_CMD_RES = tuple(re.compile(r, re.I) for r in (
    # a gate script (`gate` opens the basename or follows `-`/`_`/`.`, so aggregate.sh does not match), with flags and their
    # values only: a first argument that is not a flag, or a path or file name among the values, makes it a targeted run
    r"^(?:(?:bash|sh)\s+)?(?:\./)?(?:[\w.~-]+/)*(?:[\w.]*[-_.])?gate(?:[-_.][\w.-]*)?\.sh"
    r"(?:\s+-\S*(?:\s+(?:-\S*|\"[^\"]*\"|'[^']*'|(?![\w.-]*\.[A-Za-z]\w{0,4}(?:\s|$))[^\s/\\]+))*)?\s*$",
    r"^(?:make|just)\s+(?:ci|check|gate|test)s?" + _FLAGS + r"$",
    r"^(?:pnpm|npm|yarn)(?:\s+run)?\s+(?:check|ci|gate|test)" + _FLAGS + r"$",
    r"^cargo\s+test(?:\s+(?:--workspace|--all|--all-targets|--all-features|--release|--locked|--offline|-q|--quiet))*$",
    r"^(?:python3?\s+-m\s+)?pytest" + _FLAGS + r"$",
    r"^python3?\s+-m\s+unittest\s+discover\b(?!.*\s(?:-p|-k|--pattern)\b).*$",           # `-p`/`-k` filter it to a few tests
    r"^go\s+test" + _FLAGS + r"\s+\./\.\.\." + _FLAGS + r"$",
    r"^dotnet\s+test(?:\s+(?:-c|--configuration)\s+\w+|\s+--?(?:no-build|no-restore|nologo))*$",
))
_SPAN_RE = re.compile(r"`([^`\n]+)`")


def whole_suite_command(text):
    """The first backticked command in `text` that runs a whole suite or gate, or None. Prose never matches."""
    for span in _SPAN_RE.findall(text or ""):
        for part in re.split(r"\s*(?:&&|\|\||;)\s*", span.strip().lstrip("$").strip()):
            part = part.strip()
            if any(r.match(part) for r in SUITE_CMD_RES):
                return part
    return None


_DIR_CHANGE_RE = re.compile(r"^(?:cd|pushd)(?:\s+\S+)?$")      # a bare directory change is a prefix, never a command to match
# a Per step line or list item that opens with a step id: `Step 3a:`, `- 3:`, `Steps 3`
_STEP_REF_RE = re.compile(r"\bSteps?\s+(\d+[a-z]?)\b|^[ \t]*[-*][ \t]+(\d+[a-z]?)[ \t]*[:.)]", re.M)


def _per_step_text_without(block, skip_ids):
    """`block` minus the segments that open with a reference to a step id in `skip_ids` (a step with `full-gate:`)."""
    if not skip_ids:
        return block
    cuts = [m.start() for m in _STEP_REF_RE.finditer(block)]
    segs = [block[a:b] for a, b in zip([0] + cuts, cuts + [len(block)]) if a != b]
    keep = []
    for seg in segs:
        m = _STEP_REF_RE.match(seg)
        if m and (m.group(1) or m.group(2)) in skip_ids:
            continue
        keep.append(seg)
    return "".join(keep)


def _command_parts(text):
    """Every command in a backtick span of `text`: split on `&&`, `||`, `;`, trimmed, spaces collapsed; a bare `cd`/`pushd` dropped."""
    out = []
    for span in _SPAN_RE.findall(text or ""):
        for part in re.split(r"\s*(?:&&|\|\||;)\s*", span.strip().lstrip("$").strip()):
            part = " ".join(part.split())
            if part and not _DIR_CHANGE_RE.match(part):
                out.append(part)
    return out


def final_gate_commands(plan):
    """The commands Verification > Final gate lists (whole-suite ones left to `whole_suite_command`), as a set."""
    ver = plan.find("verification")
    out = set()
    for sub in (ver.subs if ver is not None else ()):
        if "final gate" in sub.title.lower():
            out.update(c for c in _command_parts(plan.block(sub.start + 1, sub.end))
                       if not any(r.match(c) for r in SUITE_CMD_RES))
    return out


def reused_gate_command(text, gate):
    """The first command in `text` that is one of `gate` unchanged (a filtered form differs, so it does not match)."""
    for c in _command_parts(text):
        if c in gate:
            return c
    return None


def depends_cycle(edges, start):
    """The ids along a `depends` path from `start` back to itself, or None."""
    stack, seen = [(start, [start])], set()
    while stack:
        node, path = stack.pop()
        for d in edges.get(node, ()):
            if d == start:
                return path
            if d not in seen:
                seen.add(d)
                stack.append((d, path + [d]))
    return None


def check_plan(plan, lite=False):
    """[(level, message)] with level FAIL or WARN."""
    out = []
    summary = plan.find("summary")
    if summary is None:
        out.append(("FAIL", "no Summary section"))
    if not plan.step_sections:
        out.append(("FAIL", "no Steps section"))
    elif not plan.steps:
        out.append(("FAIL", "Steps has no `### Step <id> — <title>` blocks"))
    seen = {}
    for pos, st in enumerate(plan.steps):
        if st.id in seen:
            out.append(("FAIL", "duplicate step id %s (blocks at lines %d and %d)" % (st.id, seen[st.id], st.start + 1)))
        else:
            seen[st.id] = st.start + 1
    order = {sid: pos for pos, sid in enumerate(dict.fromkeys(plan.ids()))}
    listed = set(plan.steps)      # the blocks of the Steps section
    edges = {}
    for st in plan.binding_blocks():
        pos = order[st.id]
        missing = [f for f in REQUIRED if st.field_text(f) is None or not st.field_text(f)]
        if missing:
            out.append(("FAIL", "step %s lacks: %s" % (st.id, ", ".join(missing))))
        dep = st.field_text("depends")
        if dep is not None:
            singles, ranges = parse_depends(dep)
            names = list(singles)
            for lo, hi in ranges:
                names.extend(i for i in order if _num(i) is not None and lo <= _num(i) <= hi)
            for d in sorted(set(names)):
                if d not in order:
                    out.append(("FAIL", "step %s depends on unknown step %s" % (st.id, d)))
                    continue
                edges.setdefault(st.id, []).append(d)
                # a revision's block may name a step added after it, so there only a cycle is wrong
                if st in listed and plan.step(d) in listed and order[d] >= pos:
                    out.append(("FAIL", "step %s depends on step %s, which is not earlier" % (st.id, d)))
        files = st.field_text("files") or ""
        bad = []
        for tok in PATH_TOKEN_RE.findall(files):
            tok = tok.rstrip(".:")
            if not tok or tok.startswith(("/", "~")) or drive_path(tok) or tok.lower() in ("none", "n/a"):
                continue
            if "/" in tok or re.search(r"\.\w{1,6}$", tok):
                bad.append(tok)
        if bad:
            out.append(("WARN", "step %s: non-absolute path(s) in files: %s" % (st.id, ", ".join(bad[:4]) + (" …" if len(bad) > 4 else ""))))
        phrase = points_back(plan.block(st.start + 1, st.end)) if st in plan.replacements.values() else None
        if phrase:
            out.append(("WARN", "step %s: the restated block points back to earlier text (\"%s\"); write out what it "
                        "refers to" % (st.id, " ".join(phrase.split()))))
    reported = set()
    for sid in order:
        path = depends_cycle(edges, sid)
        # a cycle of Steps blocks alone already failed as "not earlier"
        if path and reported.isdisjoint(path) and not all(plan.step(i) in listed for i in path):
            reported.update(path)
            out.append(("FAIL", "depends cycle: step %s" % " -> step ".join(path + [sid])))
    gate = final_gate_commands(plan)
    # the binding block of every step: a revision that restates a step, or adds one, replaces the original text
    for st in plan.current_steps():
        dw = st.field_text("done when") or ""
        m = GATE_ASK_RE.search(dw)
        if m and st.field_text("full-gate") is None:
            out.append(("WARN", "step %s: `done when` asks for the whole gate (%s); the orchestrator runs the gate, so "
                        "name the step's own targeted tests, or add `full-gate: <why>` if this step must run it"
                        % (st.id, m.group(0))))
        elif st.field_text("full-gate") is None:
            cmd = whole_suite_command("\n".join(st.field_text(f) or "" for f in ("do", "contract", "done when")))
            if cmd:
                out.append(("WARN", "step %s: `%s` runs the whole suite; the orchestrator runs the gate \u2014 name the step's "
                            "targeted tests, or add `full-gate: <why>`" % (st.id, cmd)))
        if gate and st.field_text("full-gate") is None:
            cmd = reused_gate_command(dw, gate)
            if cmd:
                out.append(("WARN", "step %s: `%s` is a Final-gate command; run it filtered, or add `full-gate: <why>`"
                            % (st.id, cmd)))
    ver = plan.find("verification")
    for sub in (ver.subs if ver is not None else ()):
        if "per step" in sub.title.lower():
            cmd = whole_suite_command(plan.block(sub.start + 1, sub.end))
            if cmd:
                out.append(("WARN", "Verification \u203a Per step: `%s` runs the whole suite per step; move it to Final gate" % cmd))
            skip = {st.id for st in plan.current_steps() if st.field_text("full-gate") is not None}
            cmd = reused_gate_command(_per_step_text_without(plan.block(sub.start + 1, sub.end), skip), gate)
            if cmd:
                out.append(("WARN", "Verification \u203a Per step: `%s` is a Final-gate command; run it filtered, or run it "
                            "only at the gate" % cmd))
    if not plan.planned_against:
        out.append(("WARN", "no `planned against:` header (brief freshness checks will say unknown)"))
    if summary is not None and plan.steps:
        indexed = _summary_index(plan, summary)
        # the Summary may list the Steps section alone or with the steps revisions added
        if indexed is not None and indexed not in (len(plan.steps), plan.step_count()):
            out.append(("WARN", "Summary lists %d step(s), Steps has %d block(s)" % (indexed, len(plan.steps))))
    for key, title in STANDARD_SECTIONS:
        sec = plan.find(key)
        if sec is None:
            out.append(("WARN", "no %s section%s" % (title, " (lite plans write `Lite: omitted.`)" if lite else "")))
        elif plan.is_omitted(sec) and not lite:
            out.append(("WARN", "%s is `Lite: omitted.` in a plan not checked with --lite" % title))
    return out


GUIDE_SECTIONS = ("approach", "checklist", "verify", "do / don't")
GUIDE_WORDS_MAX = 600
BACKTICK_RE = re.compile(r"`([^`\n]+)`")
NEW_MARK_RE = re.compile(r"\b(?:new|add|adds|create[sd]?)\b", re.I)


def _repo_files(root):
    """Tracked (and untracked, unignored) paths under a git root, or a bounded walk; None when root is unusable."""
    if not root or not os.path.isdir(root):
        return None
    try:
        out = subprocess.run(["git", "-C", root, "ls-files", "--cached", "--others", "--exclude-standard"],
                             capture_output=True, encoding="utf-8", errors="replace", timeout=60)
        if out.returncode == 0:
            return set(l for l in out.stdout.splitlines() if l)
    except (OSError, subprocess.SubprocessError):
        pass
    found = set()
    for dp, dns, fns in os.walk(root):
        dns[:] = [d for d in dns if not d.startswith(".") and d not in ("node_modules", "target", "build", "dist")]
        for fn in fns:
            found.add(os.path.relpath(os.path.join(dp, fn), root))
            if len(found) > 200000:
                return found
    return found


FILE_EXTS = frozenset("""go mod sum rs toml py pyi ts tsx mts cts js jsx mjs cjs json jsonc md mdx rst txt yaml yml ini cfg
    conf env cs csproj sln fs kt kts java gradle c h cc cpp hpp m mm swift rb erb php sh bash zsh fish ps1 sql proto
    graphql html htm css scss less vue svelte xml plist lock golden snap tmpl tpl j2 dockerfile make mk cmake
    ipynb""".split())


def _cited_path(tok):
    """The file path a backticked token names, or None when it isn't one (commands, flags, symbols, routes, globs)."""
    t = tok.strip()
    if not t or " " in t or "..." in t or t.startswith(("-", "$", "http://", "https://", ".")) \
            or any(c in t for c in "*<>{}|=\"'^$[]()" + ("" if drive_path(t) else "\\")):
        return None
    t = re.sub(r"(?::\d+(?:-\d+)?|::?[A-Za-z_][\w.]*)$", "", t).rstrip(",.;:")
    last = t.rstrip("/").split("/")[-1]
    if t.endswith("/") and "/" in t[:-1].lstrip("/") + "/" and not t.startswith("/"):
        return t
    m = re.search(r"\.([A-Za-z0-9]{1,10})$", last)
    if not m or m.group(1).lower() not in FILE_EXTS or last.startswith("."):
        return None
    if t.startswith("/") and not os.path.isdir("/" + t.lstrip("/").split("/")[0]):
        return None  # a route like /api/v1/users.json, not a file on this machine
    return t


def _path_known(path, files):
    if os.path.isabs(path) or path.startswith("~"):
        return os.path.exists(expanduser(path))
    p = path.lstrip("./")
    if p.endswith("/"):
        p = p.rstrip("/")
        return any(f == p or f.startswith(p + "/") or ("/" + p + "/") in ("/" + f) for f in files)
    if "/" in p:
        return any(f == p or f.endswith("/" + p) or f.startswith(p + "/") or ("/" + p + "/") in ("/" + f) for f in files)
    return any(os.path.basename(f) == p for f in files)


def check_sketches(plan, plan_dir, task_dir=None):
    """A WARN for every step whose named `sketch:` file is neither beside the plan nor in the task dir."""
    out = []
    for st in plan.binding_blocks():
        rel = named_path(st.field_text("sketch"))
        if rel and looks_like_file(rel) and not find_named(rel, plan_dir, task_dir)[1]:
            out.append(("WARN", "step %s: sketch %s does not exist beside the plan or in the task dir" % (st.id, rel)))
    return out


def check_guides(plan, plan_dir, task_dir=None, roots=()):
    """[(level, message)] for every step with a `guide:` file: exists, four sections, size, cited paths exist."""
    out = []
    files = None
    for r in roots:
        files = _repo_files(r)
        if files is not None:
            break
    for st in plan.binding_blocks():
        rel = named_path(st.field_text("guide"))
        if not rel:
            continue
        gp, found = find_named(rel, plan_dir, task_dir)
        if not found:
            out.append(("FAIL", "step %s: guide %s does not exist" % (st.id, rel)))
            continue
        text = open(gp, encoding="utf-8", errors="replace").read()
        heads = [h.strip().lower() for h in re.findall(r"^##\s+(.+?)\s*$", text, re.M)]
        missing = [h for h in GUIDE_SECTIONS if not any(x.startswith(h) for x in heads)]
        if missing:
            out.append(("FAIL", "step %s: guide lacks section(s): %s" % (st.id, ", ".join(missing))))
        words = len(re.sub(r"<!--.*?-->", "", text, flags=re.S).split())
        if words > GUIDE_WORDS_MAX:
            out.append(("WARN", "step %s: guide is %d words (aim for ≤ ~500)" % (st.id, words)))
        if files is None:
            out.append(("WARN", "step %s: guide paths not checked (no worktree or repo to check against)" % st.id))
            continue
        bad, known_in_approach, section = [], 0, ""
        for line in text.splitlines():
            m = re.match(r"^##\s+(.+?)\s*$", line)
            if m:
                section = m.group(1).strip().lower()
                continue
            if section.startswith("verify"):
                continue
            for tok in BACKTICK_RE.findall(line):
                path = _cited_path(tok)
                if not path:
                    continue
                if _path_known(path, files):
                    known_in_approach += section.startswith("approach")
                elif not NEW_MARK_RE.search(line) and path not in bad:
                    bad.append(path)
        if not known_in_approach:
            out.append(("FAIL", "step %s: guide's Approach cites no existing file in the repo — no pattern to follow"
                        " (route the step to Sonnet: `guide: none`)" % st.id))
        if bad:
            out.append(("WARN", "step %s: guide cites path(s) not in the repo (fine if the step creates them): %s"
                        % (st.id, ", ".join(bad[:5]) + (" …" if len(bad) > 5 else ""))))
    return out


def _summary_index(plan, summary):
    """Count of numbered step lines under the Summary's `- steps:` bullet; None when it has none to count."""
    lines = plan.lines[summary.start + 1:summary.end]
    on, count = False, 0
    for l in lines:
        m = FIELD_LINE_RE.match(l)
        if m:
            on = m.group(1).strip().lower() == "steps"
            if on:
                count += len(re.findall(r"(?:^|[\s;(])\d+[a-z]?\.\s+\S", m.group(2)))
            continue
        if on and SUMMARY_STEP_LINE_RE.match(l):
            count += 1
    return count or None


def is_roadmap(path, plan):
    if os.path.basename(path) == "roadmap.md":
        return True
    return not plan.steps and bool(re.search(r"^\|\s*M\s*\|\s*goal\s*\|", plan.text, re.I | re.M))


def program_check_main(path):
    spec_path = os.path.join(BIN_DIR, "orch-program-check.py")
    if not os.path.exists(spec_path):
        raise OrchError("%s missing: cannot check a roadmap" % spec_path, 2)
    spec = importlib.util.spec_from_file_location("orch_program_check", spec_path)
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    saved = list(sys.argv)
    sys.argv = [spec_path, path]
    try:
        rc = mod.main()
    finally:
        sys.argv = saved
    return rc if isinstance(rc, int) else 0


def cmd_plan_check(ns, extra):
    from . import cli
    path = ns.path
    if path is None:
        arg = getattr(ns, "task_sub", None) or ns.task
        task = cli.get_task(ns) if arg else None
        if not task:
            raise OrchError("plan-check needs a PATH or -t TASK", 1)
        for name in ("plan.md", "roadmap.md"):
            if os.path.exists(os.path.join(task, name)):
                path = os.path.join(task, name)
                break
        if path is None:
            raise OrchError("no plan.md or roadmap.md in %s" % task, 1)
    try:
        plan = parse_file(path)
    except OrchError as exc:
        print("ERROR %s" % exc)
        return 2
    if is_roadmap(path, plan):
        return program_check_main(path)
    findings = check_plan(plan, ns.lite)
    task_dir, roots = None, []
    if ns.repo:
        roots.append(ns.repo)
    arg = getattr(ns, "task_sub", None) or ns.task
    if arg:
        try:
            task_dir = cli.get_task(ns)
            stt = cli.load_status(task_dir)
            from . import status as st
            for key in ("worktree", "repo"):
                v = st.clean_value(key, stt.get(key)).value
                if v and os.path.isdir(v):
                    roots.append(v)
        except OrchError:
            pass
    if plan.header.get("repo"):
        roots.append(plan.header.get("repo").strip())
    plan_dir = os.path.dirname(os.path.abspath(path))
    findings += check_sketches(plan, plan_dir, task_dir) + check_guides(plan, plan_dir, task_dir, roots)
    for level, msg in findings:
        print("%s: %s" % (level, msg))
    fails = sum(1 for l, _ in findings if l == "FAIL")
    warns = len(findings) - fails
    print("plan-check: %s (%d fail, %d warn; %d step(s))" % ("FAIL" if fails else "OK", fails, warns, plan.step_count()))
    return 1 if fails else 0


def register(add):
    sp = add("plan-check", cmd_plan_check, "check a plan's structure (roadmaps go to orch-program-check.py)")
    sp.add_argument("path", nargs="?", default=None, metavar="PATH")
    sp.add_argument("--lite", action="store_true")
    sp.add_argument("--repo", default=None, help="checkout to resolve guide paths against (default: the task's worktree, then repo)")
