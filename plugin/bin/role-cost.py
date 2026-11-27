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
__doc__ = """role-cost.py — transcript-based cost per orchestration role.

Reads Claude Code transcripts (default ~/.claude/projects). Each subagent run is
<session>/subagents/agent-<id>.jsonl beside agent-<id>.meta.json, which names its agentType.
API requests are de-duplicated by requestId (Claude Code logs one entry per content block).

Grouped by role and tier (default; --by type for the raw agent-type view). The tier is read from
the transcript itself: the run's most common model id and `effort` field, so it is right for both
the old per-tier agent files and the post-2026-10-08 model/effort spawn parameters. Old agent names
(orch-planner-max, orch-implementer-expert, ...) fold into their role. Effort shows `?` where none
is recorded (all Haiku runs so far).

Per group: runs, median requests per run, median peak context, median prompt volume per run
(sum over requests of input + cache writes + cache reads: what each request re-reads), and total
API-equivalent $ at list prices. Then, over sessions that spawned any orch-* agent: median
implementer prompt volume and median orch-* $ per session.

An orch-planner run that was continued as the implementer (orch continue-gate) is split at the first user
message starting `orch: phase 2`: the requests before it stay `orch-planner`, those after it are
`planner-continued` (same tier column), so the continuation's cost is its own row.

The journal's `return.tokens` is a run's final context size, not this cumulative volume.

usage: role-cost.py [--since YYYY-MM-DD] [--until YYYY-MM-DD] [--root DIR] [--by tier|type]
Runs are dated by their first request. Exits 1 when no run matches: silence is not a pass.
"""
import argparse, glob, json, os, re, statistics, sys
from collections import Counter, defaultdict
for _s in (sys.stdout, sys.stderr):    # UTF-8 and "\n" on the output streams (Windows defaults to the ANSI code page and CRLF)
    try:
        _s.reconfigure(encoding="utf-8", errors=_s.errors if _s is sys.stdout else "replace", newline="\n")
    except (AttributeError, ValueError):
        pass

# List prices, $/MTok: (input, output, cache-read multiplier). Cache writes: 1.25x (5 min), 2x (1 h).
# Source: Claude API model pages (checked 2026-11-04). Update when prices change — audit step 5a.
# Haiku 5.5 is priced here at its rate up to 100K tokens; above that every rate is 5x, which this table doesn't model.
PRICES = {
    'claude-mythos-5-2': (8, 40, 0.025), 'claude-fable-5-2': (8, 40, 0.025), 'claude-fable-5-1': (10, 50, 0.025), 'claude-fable-5': (10, 50, 0.1),
    'claude-opus-5-5': (4, 20, 0.05), 'claude-opus-5': (5, 25, 0.1),
    'claude-opus-4-8': (5, 25, 0.1), 'claude-opus-4-7': (5, 25, 0.1),
    'claude-sonnet-5-5': (2, 10, 0.05), 'claude-sonnet-5': (2, 10, 0.1),
    'claude-haiku-5-5': (0.10, 0.50, 0.1), 'claude-sonnet-4-6': (3, 15, 0.1),
    'claude-haiku-4-5-20251001': (1, 5, 0.1), 'claude-haiku-4-5': (1, 5, 0.1),
}


def request_cost(usage, model):
    if model not in PRICES:
        return None
    pi, po, rm = PRICES[model]
    cc = usage.get('cache_creation') or {}
    w5 = cc.get('ephemeral_5m_input_tokens', 0) or 0
    w1 = cc.get('ephemeral_1h_input_tokens', 0) or 0
    if not cc:
        w5 = usage.get('cache_creation_input_tokens', 0) or 0
    return ((usage.get('input_tokens', 0) or 0) * pi + (w5 * 1.25 + w1 * 2) * pi
            + (usage.get('cache_read_input_tokens', 0) or 0) * pi * rm
            + (usage.get('output_tokens', 0) or 0) * po) / 1e6


def agent_key(typ):
    """Plugin agent names (`orch:<role>`) in today's spelling (`orch-<role>`), so both spellings share every label.
    A copy of orchlib.paths.agent_key (this file is loaded by path through a link); a test pins the two together."""
    if isinstance(typ, str):
        return re.sub(r'^orch:', 'orch-', typ, count=1)
    return typ


def role_of(typ):
    m = re.match(r'(orch-planner|orch-implementer)\b', typ)
    return m.group(1) if m else typ


def tier_of(models, efforts):
    model = models.most_common(1)[0][0] if models else '?'
    model = re.sub(r'^claude-', '', model)
    effort = efforts.most_common(1)[0][0] if efforts else '?'
    return f"{model}/{effort}"


PHASE2_RE = re.compile(r'\s*(?:The coordinator sent a message while you were working:\s*)?orch: phase 2', re.I)


def user_text(e):
    c = (e.get('message') or {}).get('content')
    if isinstance(c, str):
        return c
    if isinstance(c, list):
        return ' '.join(b.get('text', '') for b in c if isinstance(b, dict) and b.get('type') == 'text')
    return ''


def read_run(path, stats):
    """-> (first date, [(prompt, $)], tier, index in the list where the phase-2 message came, or None)"""
    seen, reqs, first, split = set(), [], None, None
    models, efforts = Counter(), Counter()
    with open(path, encoding='utf-8', errors='replace') as fh:
        for line in fh:
            if not line.strip():
                continue
            try:
                e = json.loads(line)
            except ValueError:
                stats['bad_lines'] += 1
                continue
            if not isinstance(e, dict):
                continue
            if e.get('type') == 'user':
                if split is None and PHASE2_RE.match(user_text(e)):
                    split = len(reqs)
                continue
            if e.get('type') != 'assistant':
                continue
            m = e.get('message') or {}
            rid = e.get('requestId') or m.get('id')
            u = m.get('usage')
            if not rid or rid in seen or not u or m.get('model') == '<synthetic>':
                continue
            seen.add(rid)
            models[m.get('model')] += 1
            if e.get('effort'):
                efforts[e['effort']] += 1
            first = first or (e.get('timestamp') or '')[:10]
            prompt = sum((u.get(k, 0) or 0) for k in ('input_tokens', 'cache_creation_input_tokens',
                                                        'cache_read_input_tokens'))
            cost = request_cost(u, m.get('model'))
            if cost is None:
                stats['unpriced_requests'] += 1
            reqs.append((prompt, cost or 0.0))
    return first, reqs, tier_of(models, efforts), split


def main():
    ap = argparse.ArgumentParser(description=__doc__.split('\n')[0])
    ap.add_argument('--since'); ap.add_argument('--until')
    ap.add_argument('--root', default=os.path.expanduser('~/.claude/projects'))
    ap.add_argument('--by', choices=('tier', 'type'), default='tier')
    a = ap.parse_args()
    stats = defaultdict(int)
    by_type = defaultdict(list)                      # type -> [(requests, peak, volume, usd)]
    by_session = defaultdict(lambda: defaultdict(float))
    for path in glob.glob(os.path.join(a.root, '**', 'subagents', 'agent-*.jsonl'), recursive=True):
        try:
            with open(path[:-len('.jsonl')] + '.meta.json', encoding='utf-8') as fh:
                typ = agent_key(json.load(fh).get('agentType') or 'unknown')
        except (OSError, ValueError):
            typ = 'unknown(no meta)'
        first, reqs, tier, split = read_run(path, stats)
        if not reqs or (a.since and first < a.since) or (a.until and first > a.until):
            continue
        parts = [(typ if a.by == 'type' else f"{role_of(typ)} {tier}", reqs)]
        if split is not None and role_of(typ) == 'orch-planner' and 0 < split < len(reqs):
            parts = [(parts[0][0], reqs[:split]),
                     ('planner-continued' if a.by == 'type' else f"planner-continued {tier}", reqs[split:])]
        for key, rs in parts:
            by_type[key].append((len(rs), max(p for p, _ in rs), sum(p for p, _ in rs), sum(c for _, c in rs)))
        if typ.startswith('orch-'):
            s = by_session[os.path.dirname(os.path.dirname(path))]
            s['orch_usd'] += sum(c for _, c in reqs)
            if typ.startswith('orch-implementer'):
                s['impl_volume'] += sum(p for p, _ in reqs)
    if stats['bad_lines']:
        print(f"note: skipped {stats['bad_lines']} unparseable line(s)", file=sys.stderr)
    if stats['unpriced_requests']:
        print(f"note: {stats['unpriced_requests']} request(s) on unpriced models counted as $0", file=sys.stderr)
    if not by_type:
        print(f"no subagent runs found under {a.root} (since={a.since}, until={a.until}) - check --root and dates")
        return 1
    med = statistics.median
    print(f"{('agent type' if a.by == 'type' else 'role  model/effort'):40}{'runs':>6}{'med req':>9}{'med peak':>10}{'med volume':>12}{'total $':>10}")
    for typ, runs in sorted(by_type.items(), key=lambda kv: -sum(r[3] for r in kv[1])):
        print(f"{typ[:40]:40}{len(runs):>6}{med(r[0] for r in runs):>9.0f}{med(r[1] for r in runs):>10,.0f}"
              f"{med(r[2] for r in runs):>12,.0f}{sum(r[3] for r in runs):>10.2f}")
    if by_session:
        vols = [s['impl_volume'] for s in by_session.values()]
        print(f"\norchestration sessions: {len(by_session)}  median implementer volume/session: {med(vols):,.0f}"
              f"  median orch-* $/session: {med(s['orch_usd'] for s in by_session.values()):.2f}")
    return 0


if __name__ == '__main__':
    sys.exit(main())
