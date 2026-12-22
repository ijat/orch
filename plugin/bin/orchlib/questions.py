"""questions.md: ask, answer, change, checkpoint. One `## Q<n> — <text>` block per question, edited through the CLI."""
import json
import os
import re
import sys
from collections import namedtuple

from . import cli
from . import journal as jr
from . import status as st
from .paths import OrchError, TEMPLATES_DIR, TaskLock, now, task_names, write_atomic

HEAD_RE = re.compile(r"^## Q(\d+)\b[ \t]*(?:[—–-]+[ \t]*)?(.*?)\s*$")
FIELD_RE = re.compile(r"^- ([a-z][a-z ]*?):[ \t]*(.*?)\s*$")
QID_RE = re.compile(r"^[Qq]?(\d+)$")
BLOCKS_RE = re.compile(r"^[A-Za-z0-9][A-Za-z0-9._-]*$")
REVERSIBLE = ("yes", "no", "unknown")
RECOMMENDED = " (recommended)"
RECOMMENDED_END_RE = re.compile(r"\(recommended\)\s*$", re.I)
OPTION_SEP_RE = re.compile(r"::|!!")             # `Label :: explanation` or `Label !! reason` (D2)
STORED_SEP_RE = re.compile(r"\s(::|!!)\s")      # the stored form, always spaced; a bare `std::vector` label is untouched
REASON_FILLER = frozenset(("n/a", "na", "none", "obvious", "self-explanatory", "not", "needed"))
MIN_REASON_WORDS = 3
OPEN_WARN = 20                                   # D8: warn at this many open questions, still park
TOPIC_MAX = 60
LABEL_MAX = 200   # an answer is the label as written; status --json never clips one, so `orch ask` bounds it
UNGROUPED = "(ungrouped)"                         # the name `orch status --json --question-group` gives questions with no group
SHOW_MAX = 10                                     # `orch checkpoint --ask` lists the first 10 by sort_key, then the count left
SHOW_IF = "show if"                               # the field `--show-if` writes: one line of JSON (D7)
MAX_CONDITIONS = 5
MAX_ANY = 10                                      # labels in one condition
HOLD_ON = "Hold on"                               # pauses a question; never a condition
SHOWN, HIDDEN, NOT_NEEDED = "shown", "hidden", "not_needed"
ANSWER_RE = re.compile(r"^(.*?)\s*\((\d{4}-\d\d-\d\dT[0-9:]+Z?)\)$", re.S)   # a stored answer and its time
ANSWERED = ("answered", "assumed")                # the statuses that hold an answer
OLD_ANSWERS = "old answers"                       # the field of replaced answers: one line of JSON, oldest first
# The characters besides CR and LF that `str.splitlines` breaks at. The escalation guard (tiers.pane_answer) reads
# questions.md that way, so one of these inside a written line could pose as a `- via: pane` line of its own.
LINE_BREAK_RE = re.compile(r"[\x0b\x0c\x1c-\x1e\x85\u2028\u2029]")
Option = namedtuple("Option", "label text kind recommended")   # kind: explanation | reason | None (a bare, old option)


class Question(object):
    def __init__(self, n, text, start, end, fields):
        self.n, self.text, self.start, self.end, self.fields = n, text, start, end, fields

    @property
    def multi(self):
        return self.fields.get("multi", "").strip().lower() == "yes"

    @property
    def status(self):
        return self.fields.get("status", "")

    def option_details(self):
        """[Option] from the `- options:` line: `Label (recommended) :: explanation | Label !! reason | Bare`."""
        raw = self.fields.get("options", "")
        out = []
        for part in raw.split("|"):
            part = part.strip()
            if not part:
                continue
            text, kind = None, None
            m = STORED_SEP_RE.search(part)
            if m:
                text, kind = part[m.end():].strip(), ("explanation" if m.group(1) == "::" else "reason")
                part = part[:m.start()].strip()
            rec = part.endswith(RECOMMENDED)
            out.append(Option(part[:-len(RECOMMENDED)].rstrip() if rec else part, text, kind, rec))
        return out

    def options(self):
        """[(label, recommended)]: labels only, whatever explanation or reason is stored."""
        return [(o.label, o.recommended) for o in self.option_details()]

    @property
    def answer(self):
        """The answer text without its `(<UTC>)` suffix; "" when there is none."""
        raw = self.fields.get("answer", "")
        m = ANSWER_RE.match(raw)
        return m.group(1) if m else raw

    @property
    def answered_at(self):
        """The time in the answer's `(<UTC>)` suffix, or None."""
        m = ANSWER_RE.match(self.fields.get("answer", ""))
        return m.group(2) if m else None

    def old_answers(self):
        """The replaced answers, oldest first, as `{answer, at, via, until[, void]}`: [] without the line, None when
        the line is not a JSON list of answers (a write then refuses rather than lose it)."""
        if OLD_ANSWERS not in self.fields:
            return []
        try:
            data = json.loads(self.fields[OLD_ANSWERS])
        except (ValueError, RecursionError):
            return None
        if not isinstance(data, list) or not all(isinstance(x, dict) and isinstance(x.get("answer"), str) for x in data):
            return None
        return data

    def conditions(self):
        """[(parent n, [labels])] from `- show if:`, all of which must hold. [] when the line is absent or malformed
        (D8): anything but a list of `{"q": <lower n>, "any": [<label>, ...]}` reads as no condition."""
        try:
            data = json.loads(self.fields.get(SHOW_IF) or "[]")
        except (ValueError, RecursionError):
            return []
        if not isinstance(data, list):
            return []
        out = []
        for item in data:
            if not isinstance(item, dict):
                return []
            n, labels = item.get("q"), item.get("any")
            if type(n) is not int or not 0 < n < self.n:
                return []
            if not isinstance(labels, list) or not labels or not all(isinstance(x, str) and x for x in labels):
                return []
            out.append((n, labels))
        return out


def questions_path(task_dir):
    return os.path.join(task_dir, "questions.md")


def read_lines(task_dir):
    path = questions_path(task_dir)
    if not os.path.exists(path):
        return []
    with open(path, "rb") as fh:
        return st.split_lines(fh.read().decode("utf-8", "surrogateescape"))


def parse(lines):
    heads = []
    for i, line in enumerate(lines):
        m = HEAD_RE.match(line.rstrip("\n"))
        if m:
            heads.append((i, int(m.group(1)), m.group(2)))
    out = []
    for k, (i, n, text) in enumerate(heads):
        end = heads[k + 1][0] if k + 1 < len(heads) else len(lines)
        fields = {}
        for line in lines[i + 1:end]:
            m = FIELD_RE.match(line.rstrip("\n"))
            if m and m.group(1) not in fields:
                fields[m.group(1)] = m.group(2)
        out.append(Question(n, text, i, end, fields))
    return out


def load_questions(task_dir):
    return parse(read_lines(task_dir))


def is_hold_on(text):
    return text.strip().lower() == HOLD_ON.lower()


def condition_state(parent, parent_state, labels):
    """What one condition says about its child: SHOWN (it holds), HIDDEN (not decided yet) or NOT_NEEDED (it never
    can: the parent is withdrawn, missing or itself not needed, or was answered otherwise)."""
    if parent is None or parent.status == "withdrawn" or parent_state == NOT_NEEDED:
        return NOT_NEEDED
    if parent.status not in ("answered", "assumed") or is_hold_on(parent.answer):
        return HIDDEN
    chosen = [x.strip() for x in parent.answer.split(MULTI_SEP)] if parent.multi else [parent.answer]
    return SHOWN if any(c in labels for c in chosen) else NOT_NEEDED


def evaluate(questions):
    """({n: state}, {n: parent n}): each question's visibility (D8) and, for one that is not shown, the parent that
    decides it: the one a hidden question waits on, or the answered-otherwise (or withdrawn, or missing) one behind a
    not-needed question, however far up the chain. Ascending ids, since a parent always has the lower one."""
    by_n, states, causes = {}, {}, {}
    for q in sorted(questions, key=lambda q: q.n):
        state, cause = SHOWN, None
        for n, labels in q.conditions():
            verdict = condition_state(by_n.get(n), states.get(n), labels)
            if verdict == NOT_NEEDED:
                state, cause = NOT_NEEDED, causes[n] if states.get(n) == NOT_NEEDED else n
                break
            if verdict == HIDDEN and state == SHOWN:
                state, cause = HIDDEN, n
        by_n[q.n], states[q.n] = q, state
        if cause is not None:
            causes[q.n] = cause
    return states, causes


def visibility(questions):
    """{n: "shown" | "hidden" | "not_needed"}, derived on every read and never stored."""
    return evaluate(questions)[0]


def split_open(questions):
    """(shown, waiting): the open questions that can be answered now and those an earlier answer has yet to decide.
    An open one that is not needed is in neither."""
    states = visibility(questions)
    opens = [q for q in questions if q.status == "open"]
    return ([q for q in opens if states[q.n] == SHOWN], [q for q in opens if states[q.n] == HIDDEN])


def open_ones(task_dir):
    return split_open(load_questions(task_dir))[0]


def waiting_ones(task_dir):
    return split_open(load_questions(task_dir))[1]


def count_line(shown, waiting):
    return "open questions: %d%s" % (shown, " (%d waiting on earlier answers)" % waiting if waiting else "")


def sort_key(q):
    b = q.fields.get("blocks", "all").strip().lower() or "all"
    if b == "all":
        return (0, 0, 0, "", q.n)
    if b == "none":
        return (2, 0, 0, "", q.n)
    first = b.split(",")[0].strip()
    if re.match(r"^\d+$", first):
        return (1, 0, int(first), "", q.n)
    return (1, 1, 0, first, q.n)


def render_file(task_dir, lines):
    return "".join(lines).encode("utf-8", "surrogateescape")


def new_file_lines(task_dir):
    try:
        with open(os.path.join(TEMPLATES_DIR, "questions.md"), encoding="utf-8") as fh:
            head = fh.read()
    except OSError as exc:
        raise OrchError("cannot read questions template: %s" % exc, 3)
    head = head.replace("<task-slug>", task_names(task_dir)[1]).rstrip("\n") + "\n"
    return st.split_lines(head)


def set_field(lines, q, key, value):
    """Replace `- key:` inside the block, or add it after the block's last field line."""
    for i in range(q.start + 1, q.end):
        m = FIELD_RE.match(lines[i].rstrip("\n"))
        if m and m.group(1) == key:
            _, ending = st.split_ending(lines[i])
            lines[i] = "- %s: %s%s" % (key, value, ending or "\n")
            return
    at = q.start + 1
    for i in range(q.start + 1, q.end):
        if FIELD_RE.match(lines[i].rstrip("\n")):
            at = i + 1
    if at > 0 and not lines[at - 1].endswith("\n"):
        lines[at - 1] += "\n"
    lines.insert(at, "- %s: %s\n" % (key, value))


def find(lines, n):
    """Q<n> as the lines hold it now (every edit moves the later blocks)."""
    return [q for q in parse(lines) if q.n == n][0]


def edit_field(lines, n, key, value):
    set_field(lines, find(lines, n), key, value)


def delete_field(lines, n, key):
    """Remove every `- key:` line of Q<n>'s block, so a second one never becomes the field."""
    q = find(lines, n)
    for i in reversed(range(q.start + 1, q.end)):
        m = FIELD_RE.match(lines[i].rstrip("\n"))
        if m and m.group(1) == key:
            del lines[i]


def one_line(text):
    """`cli.one_line`, which also joins at every other character `str.splitlines` breaks at (see LINE_BREAK_RE).
    Every text this module writes into questions.md comes through here or `json_line`."""
    return cli.one_line(LINE_BREAK_RE.sub("\n", text))


def json_line(value):
    """`value` as one line of JSON, non-ASCII text as it is except the line-breaking characters, which are escaped."""
    return LINE_BREAK_RE.sub(lambda m: "\\u%04x" % ord(m.group()), json.dumps(value, ensure_ascii=False))


def keep_old_answer(lines, n, ts, void=None):
    """Append Q<n>'s answer, if it has one, to its `- old answers:`, before the caller replaces or removes it."""
    q = find(lines, n)
    if "answer" not in q.fields:
        return
    replaced = q.old_answers()
    if replaced is None:
        raise OrchError("Q%d: its `- %s:` line is not a list of answers; fix it by hand; nothing written"
                        % (n, OLD_ANSWERS), 1)
    entry = {"answer": q.answer, "at": q.answered_at, "via": q.fields.get("via") or None, "until": ts}
    if void is not None:
        entry["void"] = void
    edit_field(lines, n, OLD_ANSWERS, json_line(replaced + [entry]))


def put_answer(lines, n, text, ts, status, via):
    """The one way an answer is written or replaced: the replaced one is kept, and `- via:` says only how this one
    arrived."""
    keep_old_answer(lines, n, ts)
    edit_field(lines, n, "status", status)
    edit_field(lines, n, "answer", "%s (%s)" % (text, ts))
    if via:
        edit_field(lines, n, "via", via)
    else:
        delete_field(lines, n, "via")


def void_answer(lines, n, ts, why):
    """Take back Q<n>'s answer (a change above it left it not shown): kept as old, the question open again."""
    keep_old_answer(lines, n, ts, why)
    delete_field(lines, n, "changed")
    delete_field(lines, n, "answer")
    delete_field(lines, n, "via")
    edit_field(lines, n, "status", "open")


def parse_qid(text):
    m = QID_RE.match((text or "").strip())
    if not m:
        raise OrchError("bad question id %r (Q3 or 3)" % text, 1)
    return int(m.group(1))


def check_reason(label, reason):
    words = reason.split()
    if len(words) < MIN_REASON_WORDS:
        raise OrchError("option %r: a `!!` reason needs at least %d words, got %r" % (label, MIN_REASON_WORDS, reason), 1)
    if all(w.strip(".,;:!?()\"'").lower() in REASON_FILLER for w in words):
        raise OrchError("option %r: the `!!` reason %r is filler; say why it cannot be explained" % (label, reason), 1)


def split_options(raw, recommended, reversible="unknown"):
    """([Option], recommended label) from `--options "Label :: explanation|Label !! reason"` (D2). Each option has
    exactly one separator; a `!!` reason never goes on the recommended option or on a `--reversible no` question."""
    parts = [one_line(o) for o in raw.split("|")] if raw else []
    if any(not o for o in parts):
        raise OrchError("--options has an empty option", 1)
    rec = (recommended or "").strip()
    opts = []
    for part in parts:
        if len(OPTION_SEP_RE.findall(part)) != 1:
            raise OrchError("option %r needs exactly one of `::` (explanation) or `!!` (reason), once; "
                            "`|`, `::` and `!!` cannot appear inside a label or text" % part, 1)
        mark = OPTION_SEP_RE.search(part).group(0)
        label, text = (x.strip() for x in OPTION_SEP_RE.split(part, 1))
        if not label or not text:
            raise OrchError("option %r needs a label before and text after `%s`" % (part, mark), 1)
        if len(label) > LABEL_MAX:
            raise OrchError("option label %r is over %d characters; a label is the short name of the option "
                            "(put the detail after `%s`)" % (label[:40] + "...", LABEL_MAX, mark), 1)
        if RECOMMENDED_END_RE.search(label):
            raise OrchError("option label %r must not end with (recommended); use --recommended" % label, 1)
        kind = "explanation" if mark == "::" else "reason"
        if kind == "reason":
            if reversible == "no":
                raise OrchError("option %r: a `--reversible no` question explains every option (`::`), none takes `!!`" % label, 1)
            check_reason(label, text)
        opts.append(Option(label, text, kind, label == rec))
    labels = [o.label for o in opts]
    if len(set(labels)) != len(labels):
        raise OrchError("--options has a duplicate option label", 1)
    if recommended is not None:
        if not opts:
            raise OrchError("--recommended needs --options", 1)
        if rec not in labels:
            raise OrchError("--recommended %r is not one of the option labels" % rec, 1)
        if opts[labels.index(rec)].kind == "reason":
            raise OrchError("the recommended option %r must be explained (`::`), not given a `!!` reason" % rec, 1)
    return opts, rec


def clean_blocks(raw):
    if raw is None:
        return "all"
    v = raw.strip()
    if v.lower() in ("all", "none"):
        return v.lower()
    items = [x.strip() for x in v.split(",")]
    if not items or any(not BLOCKS_RE.match(x) for x in items):
        raise OrchError("--blocks must be all, none or a comma list of step ids, got %r" % raw, 1)
    return ", ".join(items)


MULTI_SEP = "|"   # a multi-select answer is the chosen labels joined by `|` (a label can never contain one)


def label_key(text):
    """An answer or label as `match_label` compares them: case, spacing, a final `.` or `!` and "(recommended)" aside."""
    key = " ".join(text.split()).casefold()
    while True:
        cut = RECOMMENDED_END_RE.sub("", key).rstrip()
        if cut[-1:] in (".", "!"):
            cut = cut[:-1].rstrip()
        if cut == key:
            return key
        key = cut


def match_label(q, text):
    """The label of Q<n> that a loosely typed `text` names (D7): an exact one as it is, else the only label with the same
    `label_key`; anything else, "Hold on" included, as typed."""
    labels = [o.label for o in q.option_details()]
    if text in labels or is_hold_on(text):
        return text
    key = label_key(text)
    hits = [x for x in labels if label_key(x) == key]
    return hits[0] if key and len(hits) == 1 else text


def check_multi_answer(q, text):
    """A multi-select answer must be 1+ distinct option labels of the question, joined by `|`."""
    if is_hold_on(text):   # the pane's Hold on row pauses any question; it is not an option label
        return HOLD_ON
    labels = [o.label for o in q.option_details()]
    chosen = [match_label(q, x.strip()) for x in text.split(MULTI_SEP)]
    if any(not x for x in chosen) or any(x not in labels for x in chosen) or len(set(chosen)) != len(chosen):
        raise OrchError("Q%d takes several options: answer with distinct option labels joined by `%s` (%s)"
                        % (q.n, MULTI_SEP, " | ".join(labels)), 1)
    return MULTI_SEP.join(chosen)


def parse_show_if(raw):
    """(parent n, value) from one `--show-if "Q7=Label[,Label]"`."""
    qid, sep, value = raw.partition("=")
    value = one_line(value)
    if not sep or not value:
        raise OrchError("--show-if takes Q<n>=<label>[,<label>], got %r" % raw, 1)
    return parse_qid(qid), value


def condition_labels(parent, value):
    """The parent labels `value` names: the whole value when it is one of them, else every comma-separated piece.
    Refused when neither reading fits, or both do (D7)."""
    labels = [o.label for o in parent.option_details()]
    pieces = [x.strip() for x in value.split(",")]
    split = len(pieces) > 1 and all(x in labels for x in pieces)
    if value in labels and split:
        raise OrchError("--show-if %r is ambiguous: it is one of Q%d's labels and also several of them joined by `,`"
                        % (value, parent.n), 1)
    if value in labels:
        chosen = [value]
    elif all(x in labels for x in pieces):
        chosen = list(dict.fromkeys(pieces))
    else:
        raise OrchError("--show-if %r: not an option label of Q%d (%s)" % (value, parent.n, " | ".join(labels)), 1)
    if any(is_hold_on(x) for x in chosen):
        raise OrchError("--show-if cannot name `%s`: that answer pauses the question, it decides nothing" % HOLD_ON, 1)
    if len(chosen) > MAX_ANY:
        raise OrchError("--show-if names %d labels of Q%d; at most %d" % (len(chosen), parent.n, MAX_ANY), 1)
    return chosen


def resolve_show_if(pairs, questions, group):
    """([{"q": n, "any": labels}], the child's group) for the parsed `--show-if` pairs against the file's questions.
    A dependent shares its parents' one group (D9)."""
    by_n = dict((q.n, q) for q in questions)
    conditions, groups = [], []
    for n, value in pairs:
        parent = by_n.get(n)
        if parent is None:
            raise OrchError("--show-if: no question Q%d" % n, 1)
        if parent.status == "withdrawn":
            raise OrchError("--show-if: Q%d is withdrawn" % n, 1)
        if not parent.option_details():
            raise OrchError("--show-if: Q%d has no options to depend on" % n, 1)
        conditions.append({"q": n, "any": condition_labels(parent, value)})
        groups.append(parent.fields.get("group") or None)
    if len(set(groups)) > 1:
        raise OrchError("--show-if: the parents are in different groups; a dependent shares one group with all of them", 1)
    if group is not None and group != groups[0]:
        raise OrchError("--group %r differs from the parent's group %s; leave --group out to use it"
                        % (group, repr(groups[0]) if groups[0] else "(none)"), 1)
    return conditions, groups[0]


def cmd_ask(ns, extra):
    cli.require_write_allowed()
    task_dir = cli.get_task(ns)
    text = one_line(ns.text)
    if not text:
        raise OrchError("question text is empty", 1)
    role = cli.one_line(ns.as_role or "orchestrator")
    reversible = ns.reversible or "unknown"
    if reversible not in REVERSIBLE:
        raise OrchError("--reversible must be yes, no or unknown", 1)
    opts, rec = split_options(ns.options, ns.recommended, reversible)
    labels = [o.label for o in opts]
    blocks = clean_blocks(ns.blocks)
    multi = bool(ns.multi)
    if multi and len(opts) < 2:
        raise OrchError("--multi needs at least two --options", 1)
    if multi and ns.assume is not None:
        raise OrchError("--multi cannot be combined with --assume", 1)
    topic = cli.clip(text, TOPIC_MAX)
    if ns.topic is not None:
        topic = one_line(ns.topic)
        if not topic:
            raise OrchError("--topic is empty", 1)
    group = None
    if ns.group is not None:
        group = one_line(ns.group)
        if not group:
            raise OrchError("--group is empty", 1)
        if group == UNGROUPED:
            raise OrchError("--group %s is reserved" % UNGROUPED, 1)
    assume = None
    if ns.assume is not None:
        assume = one_line(ns.assume)
        if not assume:
            raise OrchError("--assume is empty", 1)
        if reversible != "yes":
            raise OrchError("--assume needs --reversible yes (only a reversible decision may be assumed)", 1)
        if opts and assume not in labels:
            raise OrchError("--assume %r is not one of the option labels" % assume, 1)
    show_if = [parse_show_if(x) for x in ns.show_if or []]
    if len(show_if) > MAX_CONDITIONS:
        raise OrchError("at most %d --show-if conditions" % MAX_CONDITIONS, 1)
    if show_if and assume is not None:
        raise OrchError("--show-if cannot be combined with --assume", 1)
    ts = now()
    log_role = role
    cli.log_line(ts, log_role, "x")  # validates the role name before anything is written
    repo, slug = task_names(task_dir)
    schema = jr.load_schema() if assume is not None else None
    with TaskLock(task_dir):
        lines = read_lines(task_dir) if os.path.exists(questions_path(task_dir)) else new_file_lines(task_dir)
        n = max([q.n for q in parse(lines)] or [0]) + 1
        conditions = []
        if show_if:
            conditions, group = resolve_show_if(show_if, parse(lines), group)
        if lines and not lines[-1].endswith("\n"):
            lines[-1] += "\n"
        if lines and lines[-1].strip():
            lines.append("\n")
        shown = ["%s%s %s %s" % (o.label, RECOMMENDED if o.recommended else "", "::" if o.kind == "explanation" else "!!",
                                 o.text) for o in opts]
        block = ["## Q%d — %s\n" % (n, text),
                 "- status: %s\n" % ("assumed" if assume is not None else "open"),
                 "- asked by: %s at %s\n" % (role, ts),
                 "- blocks: %s\n" % blocks,
                 "- reversible: %s\n" % reversible,
                 "- topic: %s\n" % topic]
        if group is not None:
            block.append("- group: %s\n" % group)
        if multi:
            block.append("- multi: yes\n")
        if shown:
            block.append("- options: %s\n" % " | ".join(shown))
        if conditions:
            block.append("- %s: %s\n" % (SHOW_IF, json_line(conditions)))
        if assume is not None:
            block.append("- answer: %s (%s)\n" % (assume, ts))
        data = None
        if assume is not None:
            status = None
            spath = cli.status_path(task_dir)
            if os.path.exists(spath):
                status = st.Status.load(spath)
            program, auto_ms = cli.program_info(status) if status else (False, None)
            rec_j, _ = jr.build_record(
                schema, "assumed_decision",
                [("decision", "=", assume), ("reversible", ":=", "true"), ("role", "=", role),
                 ("question", "=", "Q%d: %s" % (n, text))], ts, repo, slug, program, auto_ms)
            data = jr.encode(rec_j)
        after = parse(lines + block)
        states, causes = evaluate(after)
        open_now = sum(len(x) for x in split_open(after))
        what = ("Q%d assumed %s" % (n, assume)) if assume is not None else ("Q%d parked (blocks %s)" % (n, blocks))
        log = cli.log_line(ts, log_role, "question %s: %s" % (what, cli.clip(text, 100)))
        write_atomic(questions_path(task_dir), render_file(task_dir, lines + block), 0o644)
        if data is not None:
            jr.append(os.path.join(task_dir, "journal.jsonl"), data)
        cli.append_log(task_dir, log)
    if not conditions:
        print("Q%d %s" % (n, "assumed " + assume if assume is not None else "open (blocks %s)" % blocks))
    elif states[n] == SHOWN:
        print("Q%d open (blocks %s; shown now)" % (n, blocks))
    elif states[n] == HIDDEN:
        print("Q%d waits on Q%d (blocks %s)" % (n, causes[n], blocks))
    else:
        print("Q%d not needed (Q%d was answered otherwise)" % (n, causes[n]))
    if open_now >= OPEN_WARN:
        sys.stderr.write("warning: %d open questions are parked; group them (--group), merge duplicates or ask in "
                         "text before parking more\n" % open_now)
    return 0


def check_shown(lines, answered):
    """Refuse an answer to a question that is not shown once all of this call's answers are in `lines`: nothing is
    written unless every one of `answered` is shown (D8)."""
    states, causes = evaluate(parse(lines))
    for n in answered:
        if states[n] == HIDDEN:
            raise OrchError("Q%d waits on Q%d; nothing written" % (n, causes[n]), 1)
        if states[n] == NOT_NEEDED:
            raise OrchError("Q%d is not needed; nothing written" % n, 1)


def check_via(via):
    if via is not None and via != "pane":
        raise OrchError("--via takes only `pane`; got %r" % via, 1)
    return via


def change_effects(before, after, changed):
    """One line for each open question after Q<changed> whose status or visibility the change moved."""
    was = visibility(before)
    states, causes = evaluate(after)
    old = dict((q.n, q) for q in before)
    out = []
    for q in sorted(after, key=lambda q: q.n):
        prev = old[q.n]
        if q.n <= changed or q.status != "open" or (prev.status, was[q.n]) == (q.status, states[q.n]):
            continue
        if states[q.n] == HIDDEN:
            out.append("Q%d waits on Q%d" % (q.n, causes[q.n]))
        elif states[q.n] == NOT_NEEDED:
            out.append('Q%d not needed now (%s)'
                       % (q.n, 'answer "%s" void' % prev.answer if prev.status in ANSWERED else "was open"))
        else:
            earlier = q.old_answers()
            out.append('Q%d asked again (earlier answer "%s")' % (q.n, earlier[-1]["answer"]) if earlier
                       else "Q%d now asked" % q.n)
    return out


def unmatched_lines(before, after, answered):
    """For each answer in `answered` (ids) that is none of its question's labels and left a dependent not needed: the
    labels, and how to pick one."""
    was = visibility(before)
    states, causes = evaluate(after)
    out = []
    for q in after:
        labels = [o.label for o in q.option_details()]
        if (q.n not in answered or q.status not in ANSWERED or q.multi or not labels or q.answer in labels
                or is_hold_on(q.answer)):
            continue
        if any(states[n] == NOT_NEEDED and causes.get(n) == q.n and was[n] != NOT_NEEDED for n in states):
            out.append('Q%d: "%s" is none of its labels (%s); to pick one: orch answer Q%d "<label>" --change'
                       % (q.n, cli.clip(q.answer, 80), " | ".join(labels), q.n))
    return out


def change_answer(lines, q, text, ts, via):
    """Replace the answer of the answered Q<n> in `lines`, then take back every later answer the change leaves not
    shown (D10; one ascending pass, since a question depends only on lower ids). Returns (the new text, the lines to
    print)."""
    if q.status == "open":
        raise OrchError("Q%d is open: answer it without --change" % q.n, 1)
    if q.status not in ANSWERED:
        raise OrchError("Q%d is %s, not answered; nothing written" % (q.n, q.status or "unknown"), 1)
    text = check_multi_answer(q, text) if q.multi else match_label(q, text)
    if text == q.answer:
        raise OrchError("unchanged; nothing written", 1)
    before = parse(lines)
    was = visibility(before)
    put_answer(lines, q.n, text, ts, "answered", via)
    edit_field(lines, q.n, "changed", ts)
    check_shown(lines, [q.n])
    every = parse(lines)
    states = visibility(every)
    for later in sorted((x for x in every if x.n > q.n), key=lambda x: x.n):
        if later.status in ANSWERED and was[later.n] == SHOWN and states[later.n] != SHOWN:
            void_answer(lines, later.n, ts, "Q%d changed" % q.n)
            states = visibility(parse(lines))
    said = 'Q%d changed: "%s" -> "%s"' % (q.n, q.answer, text)
    after = parse(lines)
    return text, [said] + change_effects(before, after, q.n) + unmatched_lines(before, after, [q.n])


def cmd_answer(ns, extra):
    cli.require_write_allowed()
    task_dir = cli.get_task(ns)
    n = parse_qid(ns.qid)
    via = check_via(ns.via)
    if ns.withdraw:
        if ns.text:
            raise OrchError("--withdraw takes no answer text", 1)
        if ns.change or via:
            raise OrchError("--withdraw cannot be combined with --change or --via", 1)
        text = None
    else:
        text = one_line(ns.text or "")
        if not text:
            raise OrchError("answer needs the answer text (or --withdraw)", 1)
    ts = now()
    log = cli.log_line(ts, "orchestrator", "x")
    with TaskLock(task_dir):
        lines = read_lines(task_dir)
        match = [q for q in parse(lines) if q.n == n]
        if not match:
            raise OrchError("no question Q%d in %s" % (n, questions_path(task_dir)), 1)
        q = match[0]
        if ns.change:
            text, said = change_answer(lines, q, text, ts, via)
            log = cli.log_line(ts, "orchestrator", "question Q%d changed: %s" % (n, cli.clip(text, 100)))
        else:
            if q.status != "open":
                raise OrchError("Q%d is %s, not open; nothing written" % (n, q.status or "unknown"), 1)
            if text is not None:
                text = check_multi_answer(q, text) if q.multi else match_label(q, text)
            before = parse(lines)
            if text is None:
                edit_field(lines, n, "status", "withdrawn")
                delete_field(lines, n, "via")
                said = ["Q%d withdrawn" % n]
                log = cli.log_line(ts, "orchestrator", "question Q%d withdrawn" % n)
            else:
                put_answer(lines, n, text, ts, "answered", via)
                check_shown(lines, [n])
                said = ["Q%d answered" % n]
                log = cli.log_line(ts, "orchestrator", "question Q%d answered: %s" % (n, cli.clip(text, 100)))
            after = parse(lines)
            said += change_effects(before, after, n) + unmatched_lines(before, after, [n])
        write_atomic(questions_path(task_dir), render_file(task_dir, lines), 0o644)
        cli.append_log(task_dir, log)
    print("\n".join(said))
    return 0


def cmd_answers(ns, extra):
    """Several answers, all or nothing: every id and text is checked before the file is touched (D9). With `--auto`
    each one is an auto-answer (the pane's Auto-answer option): the question must be open, `--reversible yes`, and the
    text must be its recommended option; it becomes `assumed` and is journaled as `orch ask --assume` journals.
    `--via pane` marks each answer `- via: pane`: the user chose it in orch-pane (the escalation guard accepts such
    an answer as the user's words), so it is never combined with `--auto`."""
    cli.require_write_allowed()
    task_dir = cli.get_task(ns)
    auto = bool(ns.auto)
    via = check_via(ns.via)
    if via and auto:
        raise OrchError("--via pane cannot be used with --auto: an auto-answer is assumed, never the user's words", 1)
    role = cli.one_line(ns.as_role or "orchestrator")
    args = ns.pairs
    if len(args) % 2:
        raise OrchError("answers takes <qid> <text> pairs; got an odd number of arguments", 1)
    pairs, seen = [], set()
    for qid, raw in zip(args[::2], args[1::2]):
        n = parse_qid(qid)
        if n in seen:
            raise OrchError("Q%d is answered twice in this call; nothing written" % n, 1)
        seen.add(n)
        text = one_line(raw)
        if not text:
            raise OrchError("the answer to Q%d is empty; nothing written" % n, 1)
        pairs.append((n, text))
    ts = now()
    cli.log_line(ts, role, "x")
    repo, slug = task_names(task_dir)
    schema = jr.load_schema() if auto else None
    with TaskLock(task_dir):
        lines = read_lines(task_dir)
        before = parse(lines)
        by_n = dict((q.n, q) for q in before)
        for i, (n, text) in enumerate(pairs):
            if n not in by_n:
                raise OrchError("no question Q%d in %s; nothing written" % (n, questions_path(task_dir)), 1)
            if by_n[n].status != "open":
                raise OrchError("Q%d is %s, not open; nothing written" % (n, by_n[n].status or "unknown"), 1)
            if not auto:      # an auto-answer is the recommended label, exactly
                match = check_multi_answer if by_n[n].multi else match_label
                pairs[i] = (n, match(by_n[n], text))
            if auto:
                if by_n[n].fields.get("reversible", "unknown") != "yes":
                    raise OrchError("Q%d is not --reversible yes; it is never auto-answered; nothing written" % n, 1)
                if not any(o.recommended and o.label == text for o in by_n[n].option_details()):
                    raise OrchError("%r is not Q%d's recommended option; nothing written" % (text, n), 1)
        status = None
        spath = cli.status_path(task_dir)
        if auto and os.path.exists(spath):
            status = st.Status.load(spath)
        program, auto_ms = cli.program_info(status) if status else (False, None)
        log, journal = "", []
        for n, text in pairs:
            q = find(lines, n)
            put_answer(lines, n, text, ts, "assumed" if auto else "answered", via)
            if auto:
                log += cli.log_line(ts, role, "question Q%d assumed %s: %s" % (n, text, cli.clip(q.text, 100)))
                rec, _ = jr.build_record(
                    schema, "assumed_decision",
                    [("decision", "=", text), ("reversible", ":=", "true"), ("role", "=", role),
                     ("question", "=", "Q%d: %s" % (n, q.text))], ts, repo, slug, program, auto_ms)
                journal.append(jr.encode(rec))
            else:
                log += cli.log_line(ts, "orchestrator", "question Q%d answered: %s" % (n, cli.clip(text, 100)))
        check_shown(lines, [n for n, _ in pairs])
        after = parse(lines)
        moved = change_effects(before, after, 0) + unmatched_lines(before, after, [n for n, _ in pairs])
        write_atomic(questions_path(task_dir), render_file(task_dir, lines), 0o644)
        for data in journal:
            jr.append(os.path.join(task_dir, "journal.jsonl"), data)
        cli.append_log(task_dir, log)
    for n, text in pairs:
        print("Q%d %s" % (n, "assumed " + text if auto else "answered"))
    for line in moved:
        print(line)
    return 0


def state_words(q, states, causes):
    """A question's state now, in a few words (the dependent lines under a change)."""
    if q.status == "withdrawn":
        return "withdrawn"
    if states[q.n] == NOT_NEEDED:
        return "not needed"
    if states[q.n] == HIDDEN:
        return "waits on Q%d" % causes[q.n]
    if q.status != "open":
        return '%s "%s"' % (q.status, q.answer)
    earlier = q.old_answers()
    return 'asked again (earlier answer "%s")' % earlier[-1]["answer"] if earlier else "open"


def dependents(questions, n):
    """The questions that depend on Q<n>, directly or through others, by ascending id."""
    found, out = {n}, []
    for q in sorted(questions, key=lambda q: q.n):
        if any(parent in found for parent, _ in q.conditions()):
            found.add(q.n)
            out.append(q)
    return out


def change_lines(task_dir, questions):
    """The `changed:` lines of `orch checkpoint` and `orch resume` (D11): each answered question changed since the
    previous checkpoint (minute resolution, so a same-minute change is listed again rather than missed; every changed
    one when there was none) with the answer that stood then and the one now, and a line for each dependent's state."""
    from . import flow   # here, not at the top: it imports this module
    since = None
    for rec in flow.read_journal(task_dir):
        if flow.kind_of(rec) == "checkpoint" and isinstance(rec.get("ts"), str):
            since = rec["ts"][:16]
    states, causes = evaluate(questions)
    out = []
    for q in sorted(questions, key=lambda q: q.n):
        at = q.fields.get("changed")
        if not at or q.status not in ANSWERED or (since is not None and at[:16] < since):
            continue
        replaced = q.old_answers() or []
        voids = [i for i, x in enumerate(replaced) if x.get("void")]
        replaced = replaced[voids[-1] + 1:] if voids else replaced      # a change before it was taken back is over
        then = [x for x in replaced if since is None or str(x.get("until"))[:16] >= since] or replaced[-1:]
        if then and then[0]["answer"] == q.answer:
            continue      # changed and changed back
        out.append('changed: Q%d "%s" -> "%s" (%s)' % (q.n, then[0]["answer"] if then else "", q.answer, at))
        out.extend("  Q%d %s" % (d.n, state_words(d, states, causes)) for d in dependents(questions, q.n))
    return out


def cmd_checkpoint(ns, extra):
    cli.require_write_allowed()
    task_dir = cli.get_task(ns)
    repo, slug = task_names(task_dir)
    schema = jr.load_schema()
    ts = now()
    with TaskLock(task_dir):
        every = load_questions(task_dir)
        changes = change_lines(task_dir, every)   # against the previous checkpoint: before this one is journaled
        opens, waiting = (sorted(part, key=sort_key) for part in split_open(every))
        listed = opens[:SHOW_MAX] if ns.ask else []
        spath = cli.status_path(task_dir)
        status = st.Status.load(spath) if os.path.exists(spath) else None
        program, auto_ms = cli.program_info(status) if status else (False, None)
        rec, _ = jr.build_record(schema, "checkpoint",
                                 [("questions", ":=", str(len(opens))), ("asked", ":=", "true" if listed else "false")],
                                 ts, repo, slug, program, auto_ms)
        jr.append(os.path.join(task_dir, "journal.jsonl"), jr.encode(rec))
    if not opens:
        print("checkpoint: 0 open questions")
    elif not ns.ask:
        print("checkpoint: %d open question%s" % (len(opens), "" if len(opens) == 1 else "s"))
        for q in opens[:8]:
            print("  Q%d (blocks %s): %s" % (q.n, q.fields.get("blocks", "all"), cli.clip(q.text, 100)))
    else:
        print("checkpoint: %d open, %d shown in orch-pane. The panel is where the user answers: do not repeat the questions "
              "or their options in text, and do not open a dialog; end the turn." % (len(opens), len(listed)))
        for q in listed:
            print("  Q%d (blocks %s%s): %s" % (q.n, q.fields.get("blocks", "all") or "all", ", multi" if q.multi else "",
                                              q.fields.get("topic") or cli.clip(q.text, TOPIC_MAX)))
        if len(opens) > len(listed):
            print("%d more stay parked." % (len(opens) - len(listed)))
    if not ns.ask:
        states, causes = evaluate(every)
        for q in waiting[:8]:
            print("  Q%d waits on Q%d (blocks %s)" % (q.n, causes[q.n], q.fields.get("blocks", "all")))
        withdrawn = set(q.n for q in every if q.status == "withdrawn")
        gone = sorted((q for q in every if q.status == "open" and states[q.n] == NOT_NEEDED), key=sort_key)
        for q in gone[:8]:
            print("  Q%d not needed: Q%d was %s (blocks %s)"
                  % (q.n, causes[q.n], "withdrawn" if causes[q.n] in withdrawn else "answered otherwise",
                     q.fields.get("blocks", "all")))
    for line in changes:
        print(line)
    if ns.ask and waiting:
        print("%d wait on earlier answers; their steps stay blocked." % len(waiting))
    cli.fresh_tell(checkpoint=True, task_id="%s/%s" % (repo, slug))
    return 0


def register(add):
    sp = add("ask", cmd_ask, "park a question (or record an assumed decision)")
    sp.add_argument("text")
    sp.add_argument("--options", default=None,
                    help='"Label :: explanation|Label !! reason": every option has exactly one; a `!!` reason '
                         '(3+ words, never filler) is for a non-recommended option on a question that is not --reversible no')
    sp.add_argument("--topic", default=None, help="a short title (default: the first %d characters of the text)" % TOPIC_MAX)
    sp.add_argument("--group", default=None, help="name that batches related questions")
    sp.add_argument("--recommended", default=None)
    sp.add_argument("--blocks", default=None, help="step ids, all (default) or none")
    sp.add_argument("--reversible", default=None, help="yes | no | unknown (default)")
    sp.add_argument("--assume", default=None, help="take this option now (needs --reversible yes)")
    sp.add_argument("--multi", action="store_true", help="the user may pick several options; the answer is the labels joined by `|`")
    sp.add_argument("--show-if", dest="show_if", action="append", default=None, metavar="Q<n>=<label>",
                    help="ask this only when an earlier question was answered with that option (`Q7=A,B`: any of them); "
                         "repeatable (all must hold); the question takes its parents' group")
    sp.add_argument("--as", dest="as_role", default=None)

    sp = add("answer", cmd_answer, "resolve a question, or change an answer")
    sp.add_argument("qid")
    sp.add_argument("text", nargs="?", default=None)
    sp.add_argument("--withdraw", action="store_true")
    sp.add_argument("--change", action="store_true",
                    help="replace the answer of an answered or assumed question: the old one is kept, and a later answer "
                         "the new one leaves not shown is taken back")
    sp.add_argument("--via", default=None, help="`pane`: the user chose this answer in orch-pane (written as `- via: pane`). "
                                                 "Only the pane passes it")

    sp = add("answers", cmd_answers, "resolve several questions at once (all or nothing): <qid> <text> [<qid> <text> ...]")
    sp.add_argument("pairs", nargs="+", metavar="qid_or_text")
    sp.add_argument("--auto", action="store_true",
                    help="auto-answer: each question must be open and --reversible yes, the text its recommended option; "
                         "recorded as assumed")
    sp.add_argument("--as", dest="as_role", default=None, help="role named in the log line (default orchestrator)")
    sp.add_argument("--via", default=None, help="`pane`: the user chose these answers in orch-pane (written as `- via: pane`); "
                                                 "refused with --auto. Only the pane passes it")

    sp = add("checkpoint", cmd_checkpoint, "journal a checkpoint; --ask lists the first 10 open question ids and topics; the user answers in orch-pane")
    sp.add_argument("--ask", action="store_true")
