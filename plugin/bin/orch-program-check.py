#!/bin/sh
''':'
# sh/Python launcher: sh picks the interpreter and runs this same file with it; Python reads the block as a string.
# POSIX: python3, no probe. Git Bash on Windows: the first of python3, python, py -3 that runs (the Microsoft Store
# python3 stub does not). No backslash and no three quotes in a row in this block (Python reads it as a string).
# --orch-launcher-probe (only as the first argument): exit 0 when a Python would start, 127 when not; runs nothing else.
# The git hook shims ask before they exec the launcher, so "no Python" can never be mistaken for a chained hook's 127.
probe=
[ "${1:-}" = --orch-launcher-probe ] && probe=1
case $(uname -s 2>/dev/null) in
MINGW*|MSYS*|CYGWIN*)
    f=$0
    command -v cygpath >/dev/null 2>&1 && f=$(cygpath -w "$0")
    for py in python3 python "py -3"; do
        if $py -c 'import sys; sys.exit(sys.version_info < (3, 9))' >/dev/null 2>&1; then
            [ -n "$probe" ] && exit 0
            exec $py "$f" "$@"
        fi
    done
    echo "${0##*/}: no working Python 3.9+ found (tried python3, python, py -3)" >&2
    exit 127 ;;
esac
if [ -n "$probe" ]; then    # no Python is started here
    command -v python3 >/dev/null 2>&1 && exit 0
    echo "${0##*/}: python3 not found" >&2
    exit 127
fi
exec python3 "$0" "$@"
'''
__doc__ = """Check a program roadmap's milestone table against the program-mode floors.

Usage: orch-program-check.py <roadmap.md>
Prints one line per finding (FAIL / WARN) and a final verdict line. Exit 0 = no FAIL, 1 = FAIL,
2 = unreadable or no milestone table. Rules and their reasons: ${CLAUDE_PLUGIN_ROOT}/skills/orchestrate/PROGRAM.md.
"""
import re, sys
for _s in (sys.stdout, sys.stderr):    # UTF-8 and "\n" on the output streams (Windows defaults to the ANSI code page and CRLF)
    try:
        _s.reconfigure(encoding="utf-8", errors=_s.errors if _s is sys.stdout else "replace", newline="\n")
    except (AttributeError, ValueError):
        pass

COLS = ["m", "depends", "mode", "tiers", "sensitive", "review", "merge", "you", "size", "confidence"]
HEADER = ["M", "goal", "depends on", "mode", "tiers", "sensitive", "review", "merge", "you", "size", "confidence"]
HEADER_SPLIT = HEADER + ["split"]   # current format; the 11-column HEADER is the old one (programs in flight) and only WARNs
CONTRACT_RE = re.compile(r"^\s*-\s*(C\d+)\s*\(\s*M(\d+)\s*(?:→|->)\s*(M\d+(?:\s*,\s*M\d+)*)\s*\)")
SPLIT_KINDS = ("premise", "see", "ship", "span")
WEIGHT = {"S": 1, "M": 2, "L": 4}
SPAN_WEIGHT_WARN = 8      # heuristic only: no size effect on review rounds was found (n=14, 2026-10-15)
SPAN_LEN_WARN = 3         # more milestones than this in one review span → WARN


def sections(text):
    out, cur = {}, None
    for line in text.splitlines():
        m = re.match(r"^##\s+(.*?)\s*$", line)
        if m:
            cur = m.group(1).strip().lower(); out[cur] = []
        elif cur is not None:
            out[cur].append(line)
    return out


def cells(line):
    return [c.strip() for c in line.strip().strip("|").split("|")]


def parse_table(lines, fails):
    """(rows, has_split) or None. Two headers are accepted: the 12-column one with `split` and the old 11-column one."""
    rows, header_seen, header = [], False, HEADER
    for ln in lines:
        if not ln.strip().startswith("|"):
            continue
        c = cells(ln)
        if not header_seen:
            low = [x.lower() for x in c]
            if low == [h.lower() for h in HEADER_SPLIT]:
                header = HEADER_SPLIT
            elif low != [h.lower() for h in HEADER]:
                fails.append(f"milestone table header must be: | {' | '.join(HEADER_SPLIT)} |")
                return None
            header_seen = True; continue
        if all(re.fullmatch(r":?-{3,}:?", x) for x in c):
            continue
        if len(c) != len(header):
            fails.append(f"row has {len(c)} cells, expected {len(header)}: {ln.strip()}"); continue
        r = dict(zip(["m", "goal"] + COLS[1:] + ["split"], c))
        r["raw"] = ln.strip()
        rows.append(r)
    return (rows, header is HEADER_SPLIT) if header_seen else None


def main():
    if len(sys.argv) != 2:
        print(__doc__.strip().splitlines()[2]); return 2
    try:
        text = open(sys.argv[1], encoding="utf-8").read()
    except OSError as e:
        print(f"ERROR cannot read {sys.argv[1]}: {e}"); return 2
    text = re.sub(r"<!--.*?-->", "", text, flags=re.S)   # guidance comments are not content
    sec = sections(text)
    fails, warns = [], []
    if "milestones" not in sec:
        print("ERROR no '## Milestones' section"); return 2
    parsed = parse_table(sec["milestones"], fails)
    if parsed is None or (not parsed[0] and not fails):
        for f in fails: print("FAIL", f)
        print("ERROR no milestone table rows"); return 2
    rows, has_split = parsed
    if not has_split:
        warns.append("milestone table has no `split` column — old format; add it so each milestone names what forces the split")

    # --- value validation ---
    ms = []
    for r in rows:
        bad = []
        if not re.fullmatch(r"\d+", r["m"]): bad.append("M")
        if r["mode"] not in ("standard", "lite"): bad.append("mode")
        if r["review"] not in ("-", "skip", "code", "code+sec"): bad.append("review")
        if r["merge"] not in ("-", "yes"): bad.append("merge")
        if r["size"] not in WEIGHT: bad.append("size")
        if r["confidence"] not in ("high", "med", "low"): bad.append("confidence")
        if r["depends"] != "-" and not re.fullmatch(r"\d+(\s*,\s*\d+)*", r["depends"]): bad.append("depends on")
        if bad:
            fails.append(f"M{r['m']}: invalid {', '.join(bad)} — {r['raw']}"); continue
        r["n"] = int(r["m"])
        r["deps"] = [] if r["depends"] == "-" else [int(x) for x in r["depends"].split(",")]
        ms.append(r)
    nums = [r["n"] for r in ms]
    if ms and nums != list(range(1, len(ms) + 1)):
        fails.append(f"milestones must be numbered 1..N in run order, got {nums}")
    known = set(nums)
    by_n = {r["n"]: r for r in ms}
    reviewed = [r["n"] for r in ms if r["review"] in ("code", "code+sec")]   # `skip` is not a review

    pending = []   # milestones since the last code review, not yet merged
    for r in ms:
        n = r["n"]
        # F: never merge unreviewed code by accident; `skip` is a deliberate, user-approved no-review
        if r["merge"] == "yes" and r["review"] == "-":
            fails.append(f"M{n}: merge point without a review — review it, or mark `skip` if a review would add nothing")
        if r["review"] in ("code", "code+sec"):
            pending = []
        else:
            pending.append(n)
        if r["merge"] == "yes":
            carried = [k for k in pending if by_n[k]["review"] == "-"]
            if r["review"] == "skip" and carried:
                fails.append(f"M{n}: `skip` merge would also ship unreviewed {', '.join('M%d' % k for k in carried)} — review them, or mark each `skip`")
            pending = []
        # F: sensitive areas reviewed in place
        if r["sensitive"] != "-":
            if r["review"] in ("-", "skip"):
                fails.append(f"M{n}: touches {r['sensitive']} but is not reviewed in place")
            elif r["review"] == "code":
                warns.append(f"M{n}: sensitive ({r['sensitive']}) with code review only — fine only if the user declined the security reviewer")
            if r["mode"] == "lite":
                warns.append(f"M{n}: lite mode on a sensitive milestone (lite rules exclude sensitive areas)")
            if "haiku" in r["tiers"]:
                warns.append(f"M{n}: haiku tier on a sensitive milestone")
        # F: dependencies point backwards at existing milestones
        for d in r["deps"]:
            if d not in known:
                fails.append(f"M{n}: depends on M{d}, which does not exist")
            elif d >= n:
                fails.append(f"M{n}: depends on M{d}, which runs at or after it")
        # W: tier/size mismatches; the first <model>/<effort> token is the milestone planner's tier (lite rows: one agent, its own tier)
        pt = re.search(r"\b(?:haiku|sonnet|opus|fable)/(?:low|medium|high|xhigh|max)\b", r["tiers"])
        if r["mode"] != "lite" and pt and pt.group(0) != "opus/high":
            warns.append(f"M{n}: milestone planner tier {pt.group(0)}: milestone plans run at opus/high (SKILL.md § Tier selection)")
        if r["mode"] == "lite" and r["size"] != "S":
            warns.append(f"M{n}: lite on a size-{r['size']} milestone (lite rules: one area, one settled design, nothing sensitive)")

    if ms:
        last = ms[-1]
        if last["review"] == "-" or last["merge"] != "yes":
            fails.append(f"M{last['n']} (last): must be a merge point, and a review point or `skip`")

    # F/W: every milestone but the last names what forces the split from the next one (12-column tables only)
    if has_split:
        produced = {}   # contract id -> producing milestone
        for ln in sec.get("contracts between milestones", []):
            m = CONTRACT_RE.match(ln)
            if m:
                produced[m.group(1)] = int(m.group(2))
        for i, r in enumerate(ms):
            n, sp = r["n"], r["split"]
            if i == len(ms) - 1:
                if sp != "-":
                    warns.append(f"M{n} (last): split should be `-` (nothing follows it), got `{sp}`")
                continue
            if sp in ("", "-"):
                fails.append(f"M{n}: no split reason — name what forces the split from M{n + 1}: premise, see, ship or span")
                continue
            m = re.match(r"(premise|see|ship|span)\b\s*(:?)\s*(.*)$", sp, re.I)
            if not m or (m.group(1).lower() != "premise" and (m.group(2) != ":" or not m.group(3).strip())):
                fails.append(f"M{n}: split reason must start with `premise`, `see:`, `ship:` or `span:` followed by the reason — got `{sp}`")
                continue
            kind, rest = m.group(1).lower(), m.group(3).strip()
            if kind == "premise":
                if not rest:
                    fails.append(f"M{n}: `premise` split names no premise — say what only M{n} settles, or `premise C<n>`")
                    continue
                for cid in re.match(r"(?:C\d+(?:\s*,\s*C\d+)*)?", rest).group(0).replace(" ", "").split(","):
                    if cid and produced.get(cid) != n:
                        fails.append(f"M{n}: split names {cid}, a contract M{n} does not produce")
            elif kind == "see" and r["you"] == "-":
                fails.append(f"M{n}: split `see:` but the `you` cell is `-` — no user stop to see it at")
            elif kind == "ship" and r["merge"] != "yes":
                fails.append(f"M{n}: split `ship:` but the milestone is not a merge point")
            elif kind == "span" and "L" not in (r["size"], ms[i + 1]["size"]):
                warns.append(f"M{n}: split `span:` but neither M{n} nor M{n + 1} is size L")

    # F: a contract's producer is reviewed before its first consumer starts
    for ln in sec.get("contracts between milestones", []):
        m = CONTRACT_RE.match(ln)
        if not m:
            continue
        cid, p = m.group(1), int(m.group(2))
        cons = [int(x) for x in re.findall(r"M(\d+)", m.group(3))]
        missing = [x for x in [p] + cons if x not in known]
        if missing:
            fails.append(f"{cid}: names missing milestone(s) {', '.join('M%d' % x for x in missing)}"); continue
        first = min(cons)
        if first <= p:
            fails.append(f"{cid}: consumer M{first} runs at or before producer M{p}"); continue
        if not any(p <= k < first for k in reviewed):
            fails.append(f"{cid}: M{p}'s contract is not reviewed before M{first} builds on it (need a review point in M{p}..M{first - 1})")

    # W: review spans — too long, too heavy, or every milestone reviewed
    start = 1
    for k in reviewed:
        span = [by_n[i] for i in range(start, k + 1) if i in by_n]
        if len(span) > SPAN_LEN_WARN:
            warns.append(f"review at M{k} covers {len(span)} milestones (M{start}–M{k})")
        w = sum(WEIGHT[r["size"]] for r in span)
        if w > SPAN_WEIGHT_WARN:
            warns.append(f"review at M{k} covers size weight {w} (S=1 M=2 L=4; heuristic limit {SPAN_WEIGHT_WARN})")
        start = k + 1
    if len(ms) >= 4 and len(reviewed) == len(ms):
        warns.append("every milestone is a review point — over-review; batch the low-risk ones")

    # W: shape sanity — a roadmap that is really a single plan
    if 0 < len(ms) <= 2:
        warns.append(f"only {len(ms)} milestone(s) — consider a single plan")
    elif ms and not any(r["review"] in ("code", "code+sec") or r["merge"] == "yes" or r["you"] != "-" for r in ms[:-1]):
        warns.append("no review, merge or user stop before the last milestone — this is a single plan with headings")

    # W: a roadmap must say why it is one: the user asked, or a premise only earlier work settles
    shape = re.search(r"(?m)^-\s*shape:\s*(.*?)\s*$", text)
    if shape is None:
        warns.append("no 'shape:' line — name the roadmap test that held (user asked: \"<quote>\" | premise: <what only earlier work settles>)")
    elif "user asked" not in shape.group(1).lower() and "premise:" not in shape.group(1).lower():
        warns.append("shape line names neither 'user asked' nor 'premise:' — a roadmap needs the user's request or a premise only earlier work settles")

    # W: low confidence needs a probe
    probes = "\n".join(sec.get("premises and probes", []))
    for r in ms:
        if r["confidence"] == "low" and not re.search(rf"\bM{r['n']}\b", probes):
            warns.append(f"M{r['n']}: confidence low but no M{r['n']} entry in 'Premises and probes'")

    for f in fails: print("FAIL", f)
    for w in warns: print("WARN", w)
    print(f"{'FAIL' if fails else 'OK'}: {len(ms)} milestones, review points {['M%d' % k for k in reviewed]}, "
          f"{len(fails)} fail, {len(warns)} warn")
    return 1 if fails else 0


if __name__ == "__main__":
    sys.exit(main())
