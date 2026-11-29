"""orch usage: estimate the account's rolling 5h usage between statusline samples, and the dynamic stop line.

est = window high-water sample + k x API-equivalent cost of every transcript (all sessions, all subagents)
since that sample; k (5h points per $) is calibrated per window from the samples themselves.
line = clamp(100 - S - R - U, LINE_MIN, LINE_MAX): R = what stopping everything still costs, U = uncertainty.

Reads only local files under H = $ORCH_USAGE_HOME or ~/.claude, plus the .claude.json beside H (~/.claude.json: the
logged-in account); writes only its state dir ($ORCH_USAGE_STATE or <orch data>/cache/usage/, atomic writes, never required).
No network. I/O loaders are separate from compute(), which is pure (no files, no clock) so replays can drive it.

Account rule: the samples of one account only. Every log line may carry the account (7th field: the key
`<first 8 chars of oauthAccount.accountUuid>.<first 8 of oauthAccount.organizationUuid, or '-' when that is unreadable>`;
'-' or absent = untagged). One login can sit in several organizations with separate limits, so the organization is part of
the key; an old 8-char tag (the account alone) equals no key, so it reads as another subscription. The current account is
the logged-in one: that key from the .claude.json beside H; only when that gives no valid id, the tag of the newest log line (an
untagged newest line then filters nothing). A log with no tagged line at all filters nothing either. The current
account's tagged lines are kept whenever they were written (A -> B -> A keeps A's earlier window), other accounts' lines
are dropped, and untagged log lines and legacy-cache samples count only from T, the first line of the current account's
latest run (walking back from its newest line, a run is ended only by a line of another account; untagged lines never
break it; no line of the current account yet = no untagged or legacy sample counts); a legacy sample is also dropped when
another account's log line from the same render (LEGACY_MATCH) has the same value. The writer tags a line from the
payload's own history (an unchanged payload keeps its sid's last tag, looked up over the whole log), so a stale render
after /login stays with the old account even when it is the newest line; the file's account is only a guess for a payload
never seen before. k history (k.json) is kept per account (`by_acct`); a tagged account never reads or writes the
top-level k, which stays the untagged fallback.

Known limit: usage made outside this machine's transcripts (claude.ai, other devices) is invisible
until the next sample shows it; U and the window high-water bound it, nothing more.
"""
import bisect
import collections
import datetime
import glob
import json
import os
import subprocess
import sys
import tempfile
import time

# -- constants (D3 defaults kept by the Step 0 backtest; Q1 amendments: k early-window guard, STALE near the line)
S_PTS = 1.0            # safety slack, points
U0 = 1.0               # fixed uncertainty, points
U1 = 0.5               # uncertainty per extrapolated point
TURNS = 4              # orchestrator pause turns in the reserve
LINE_MIN, LINE_MAX = 80.0, 99.0
WARN_MARGIN = 5.0      # WARN at est >= line - 5 ...
WARN_ETA = 1800        # ... or when the line is < 30 min away at the current burn
STALE_AGE = 300        # STALE: anchor older than this ...
STALE_NEAR = 10.0      # ... while est >= line - 10
LEGACY_LINE, LEGACY_WARN = 95.0, 90.0   # no k at all
WINDOW = 18000
WEEK = 7 * 86400
GROUP = 120            # reset epochs within 120 s are one window
IDLE_MAX = 3600        # a transcript idle longer than this is not live, unless its liveness is confirmed
K_MIN_HW, K_MIN_COST = 5.0, 0.05        # below either: k from this window is meaningless
K_PERSIST_HW = 20.0    # persist a window's k only from hw >= 20 (and the guard satisfied)
GUARD_VALUES = 3       # k guard: >= 3 distinct sample values in the window ...
GUARD_SPAN = 10.0      # ... spanning >= 10 points ...
GUARD_COST = 5.0       # ... and >= $5 of window cost up to the anchor; else k <= trailing p90
K_TRAIL = 10           # windows kept for the trailing k distribution
BURN_SPAN = 600
PROJ7_SPAN = 20 * 3600  # 7d_proj only from >= 20 h of same-window 7d samples (a day's average, not a busy hour's slope)

# $/MTok input, output, cache-read multiplier (TIERS.md rows; older ids for history). Longest id prefix wins.
PRICES = {
    'claude-mythos-5-2': (8, 40, 0.025), 'claude-fable-5-2': (8, 40, 0.025), 'claude-fable-5-1': (10, 50, 0.025), 'claude-fable-5': (10, 50, 0.1),
    'claude-opus-5-5': (4, 20, 0.05), 'claude-opus-5': (5, 25, 0.1),
    'claude-opus-4-8': (5, 25, 0.1), 'claude-opus-4-7': (5, 25, 0.1),
    'claude-sonnet-5-5': (2, 10, 0.1), 'claude-sonnet-5': (2, 10, 0.1),
    'claude-haiku-5-5': (0.10, 0.50, 0.1), 'claude-sonnet-4-6': (3, 15, 0.1),
    'claude-haiku-4-5': (1, 5, 0.1),
}
TOP_PRICE = max(PRICES.values())   # unknown model: never $0
STATES = {'OK': 0, 'WARN': 1, 'STOP': 2, 'STALE': 3, 'UNKNOWN': 4}

Req = collections.namedtuple('Req', 't model i w5 w1 rd o key')
# alive: registry / meta.json says so (idle not applied); confirmed: positively known to be running, so going quiet never
# drops it from R -- a main session the registry (or $CLAUDE_PID) shows running, or a subagent without `finished: true`
# whose parent session the registry shows running. Without a registry nothing is confirmed and IDLE_MAX applies.
KeyInfo = collections.namedtuple('KeyInfo', 'sub sid alive confirmed')
KeyInfo.__new__.__defaults__ = (False,)


# -- pure helpers --------------------------------------------------------------------------------

def price(model):
    best = None
    for pre, row in PRICES.items():
        if model and model.startswith(pre) and (best is None or len(pre) > len(best)):
            best = pre
    return PRICES[best] if best else TOP_PRICE


def cost(r):
    pi, po, rm = price(r.model)
    return (r.i * pi + (r.w5 * 1.25 + r.w1 * 2) * pi + r.rd * pi * rm + r.o * po) / 1e6


def q90(vals):
    v = sorted(vals)
    return v[min(len(v) - 1, int(0.9 * len(v)))]


def k_guard(k_raw, n_values, span, cost_base, trailing, k_prev):
    """-> (k, capped). Until the window shows enough evidence, k is clamped to the trailing p90
    (fewer than 3 trailing windows: the previous window's k; none: unclamped)."""
    if n_values >= GUARD_VALUES and span >= GUARD_SPAN and cost_base >= GUARD_COST:
        return k_raw, False
    cap = q90(trailing) if len(trailing) >= 3 else k_prev
    if cap is not None and k_raw > cap:
        return cap, True
    return k_raw, False


def fmt_dur(secs):
    if secs is None:
        return '?'
    secs = max(0, int(secs))
    return '%dh%dm' % (secs // 3600, secs % 3600 // 60)


class Cum:
    """Cumulative cost over time-sorted requests; C(a, b) = cost of requests with a < t <= b."""

    def __init__(self, reqs):
        rs = sorted(reqs, key=lambda r: r.t)
        self.t = [r.t for r in rs]
        self.c = []
        acc = 0.0
        for r in rs:
            acc += cost(r)
            self.c.append(acc)

    def at(self, t):
        i = bisect.bisect_right(self.t, t)
        return self.c[i - 1] if i else 0.0

    def between(self, a, b):
        return max(0.0, self.at(b) - self.at(a))


def _window(samples, now):
    """-> (r5, rolled). Newest future reset anyone has seen; else the latest past one (rolled)."""
    fut = [s[2] for s in samples if s[2] is not None and s[2] > now]
    if fut:
        return max(fut), False
    past = [s[2] for s in samples if s[2] is not None]
    return (max(past), True) if past else (None, False)


def _anchor(samples, r5):
    win = [s for s in samples if s[2] is not None and abs(s[2] - r5) <= GROUP and s[1] is not None]
    if not win:
        return None
    hw = max(s[1] for s in win)
    ta = max(s[0] for s in win if s[1] >= hw - 0.5)
    return hw, ta, win


def _seven(s7, now):
    """-> (p7 hw, t_anchor7, r7, proj) or Nones."""
    fut = [s[2] for s in s7 if s[2] is not None and s[2] > now]
    if not fut:
        return None, None, None, None
    r7 = max(fut)
    win = [s for s in s7 if abs(s[2] - r7) <= GROUP and s[1] is not None]
    if not win:
        return None, None, r7, None
    hw = max(s[1] for s in win)
    ta = max(s[0] for s in win if s[1] >= hw - 0.5)
    recent = sorted((s for s in win if s[0] >= now - 86400), key=lambda s: s[0])
    proj = None
    if recent and recent[-1][0] - recent[0][0] >= PROJ7_SPAN:
        slope = max(0.0, (hw - recent[0][1]) / max(1.0, recent[-1][0] - recent[0][0]))
        proj = hw + slope * (r7 - now)
    return hw, ta, r7, proj


class Estimate:
    def __init__(self, **kw):
        self.__dict__.update(kw)

    @property
    def code(self):
        return STATES[self.state]

    def fields(self, wait=None):
        """Ordered (name, value) pairs; value None prints as '?'."""
        f = [('state', self.state), ('5h', self.p5), ('5h_age', self.age5), ('7d', self.p7), ('7d_age', self.age7),
             ('reset_5h', self.reset5), ('reset_in', self.reset_in)]
        if self.state == 'UNKNOWN' and getattr(self, 'reason', None):
            f.append(('reason', self.reason))
        else:
            f += [('est', self.est), ('line', self.line), ('eta_line', self.eta_line), ('burn', self.burn),
                  ('k', self.k), ('k_src', self.k_src), ('sessions', self.sessions), ('agents', self.agents),
                  ('burn_others', self.burn_others), ('7d_proj', self.proj7)]
        if wait is not None:
            f.append(('wait', wait))
        return f

    def text(self, wait=None):
        out = []
        for name, v in self.fields(wait):
            if v is None:
                s = '?'
            elif name in ('est', 'line'):
                s = '%.1f' % v
            elif name in ('burn', 'burn_others'):
                s = '%.2f/min' % v
            elif name == 'k':
                s = '%.2f' % v
            elif name in ('5h', '7d', '7d_proj'):
                s = '%d' % int(v + 0.5)
            elif isinstance(v, float):
                s = '%d' % int(v)
            else:
                s = str(v)
            out.append('%s=%s' % (name, s))
        return ' '.join(out)

    def as_dict(self, wait=None):
        d = {}
        for name, v in self.fields(wait):
            if name in ('5h', '7d', '7d_proj') and v is not None:
                v = int(v + 0.5)
            elif name in ('est', 'line') and v is not None:
                v = round(v, 1)
            elif name in ('burn', 'burn_others', 'k') and v is not None:
                v = round(v, 2)
            elif name in ('5h_age', '7d_age') and v is not None:
                v = int(v)
            d[name] = v
        return d


def unknown(reason, p5=None, age5=None, p7=None, age7=None, reset5=None, reset_in=None):
    return Estimate(state='UNKNOWN', p5=p5, age5=age5, p7=p7, age7=age7, reset5=reset5, reset_in=reset_in,
                    reason=reason, persist=None)


def compute(s5, s7, reqs, keys, now, k_hist=None, line_override=None, warn_override=None, session=None):
    """Pure. s5: [(t, p5, r5, sid)]; s7: [(t, p7, r7)]; reqs: [Req]; keys: {key: KeyInfo};
    k_hist: {'k': float|None, 'windows': [[r5, k], ...]}. -> Estimate (persist = (r5, k) to store, or None)."""
    k_hist = k_hist or {}
    r5, rolled = _window(s5, now)
    p7, ta7, r7, proj7 = _seven(s7, now)
    age7 = (now - ta7) if ta7 is not None else None
    if r5 is None:
        return unknown('no-sample', p7=p7, age7=age7)
    hist = [w for w in (k_hist.get('windows') or []) if isinstance(w, (list, tuple)) and len(w) == 2]
    trailing = [float(k) for wr5, k in hist if abs(wr5 - r5) > GROUP and k and k > 0]
    k_prev = k_hist.get('k')
    k_prev = float(k_prev) if isinstance(k_prev, (int, float)) and k_prev > 0 else None
    C = Cum(reqs)
    persist = None
    if rolled:
        # reset passed and no sample of the new window yet: hw = 0 from the old reset (at most one window back)
        hw = 0.0
        ta = ws = max(float(r5), now - WINDOW)
        reset5, reset_in = None, None
        k, k_src = (k_prev, 'prev') if k_prev else (None, 'none')
    else:
        hw, ta, win = _anchor(s5, r5)
        ws = r5 - WINDOW
        reset5, reset_in = int(r5), fmt_dur(r5 - now)
        base = C.between(ws, ta)
        if hw >= K_MIN_HW and base >= K_MIN_COST:
            vals = set(int(s[1] + 0.5) for s in win)
            span = hw - min(s[1] for s in win)
            k, capped = k_guard(hw / base, len(vals), span, base, trailing, k_prev)
            k_src = 'window'
            if not capped and hw >= K_PERSIST_HW and len(vals) >= GUARD_VALUES and span >= GUARD_SPAN \
                    and base >= GUARD_COST:
                persist = (int(r5), k)
        elif k_prev:
            k, k_src = k_prev, 'prev'
        else:
            k, k_src = None, 'none'
    ext = k * C.between(ta, now) if k else 0.0
    est = hw + ext

    # reserve: what stopping everything still costs
    bykey = collections.defaultdict(list)
    for r in reqs:
        if r.t <= now:
            bykey[r.key].append(r)
    reserve = 0.0
    n_sess = n_agents = 0
    for key, rs in bykey.items():
        info = keys.get(key)
        if info is None or not info.alive:
            continue
        rs.sort(key=lambda r: r.t)
        last = rs[-1]
        idle = now - last.t
        # a confirmed-live session or agent idle past its TTL wakes with a full context re-write: it stays in R for as
        # long as it has a request in this window; only unconfirmed transcripts are cut at IDLE_MAX
        if idle > IDLE_MAX and not (info.confirmed and last.t > ws):
            continue
        if info.sub:
            n_agents += 1
        else:
            n_sess += 1
        pi, po, rm = price(last.model)
        ctx = last.i + last.w5 + last.w1 + last.rd
        outs = sorted(r.o for r in rs[-10:])
        out = outs[len(outs) // 2]
        ttl = 3600 if (last.w1 > last.w5 or (last.w5 == 0 and last.w1 == 0 and not info.sub)) else 300
        rd_cost = (ctx * pi * rm + out * po) / 1e6
        wr_cost = ctx * pi * (2 if ttl == 3600 else 1.25) / 1e6
        pend = wr_cost if idle > ttl - 60 else 0.0
        reserve += (rd_cost if info.sub else TURNS * rd_cost) + pend
    R = (k or 0.0) * reserve
    U = U0 + U1 * ext
    if line_override is not None:
        line = float(line_override)
    elif k is None:
        line = LEGACY_LINE
    else:
        line = min(LINE_MAX, max(LINE_MIN, 100 - S_PTS - R - U))
    if warn_override is not None:
        warn_at = float(warn_override)
    elif k is None and line_override is None:
        warn_at = LEGACY_WARN
    else:
        warn_at = line - WARN_MARGIN

    burn = (k or 0.0) * C.between(now - BURN_SPAN, now) / (BURN_SPAN / 60.0)
    other = [r for r in reqs if session is None or keys.get(r.key) is None or keys[r.key].sid != session]
    burn_others = (k or 0.0) * Cum(other).between(now - BURN_SPAN, now) / (BURN_SPAN / 60.0) if other else 0.0
    eta = (line - est) / burn * 60 if burn > 0.01 and est < line else None
    age5 = now - ta
    if est >= line:
        state = 'STOP'
    elif age5 > STALE_AGE and est >= line - STALE_NEAR:
        state = 'STALE'
    elif est >= warn_at or (warn_override is None and eta is not None and eta < WARN_ETA):
        state = 'WARN'
    else:
        state = 'OK'
    own = [r.t for r in reqs if session is not None and keys.get(r.key) is not None
           and keys[r.key].sid == session and not keys[r.key].sub and r.t <= now]
    return Estimate(state=state, p5=hw, age5=age5, p7=p7, age7=age7, reset5=reset5, reset_in=reset_in,
                    est=est, line=line, eta_line=fmt_dur(eta) if eta is not None else None, burn=burn, k=k,
                    k_src=k_src, sessions=n_sess, agents=n_agents, burn_others=burn_others, proj7=proj7,
                    ext=ext, R=R, U=U, persist=persist, window=r5, rolled=rolled,
                    own_last=max(own) if own else None, t_sample=max(s[0] for s in s5))


# -- I/O -----------------------------------------------------------------------------------------

def home_dir():
    from .paths import user_home
    return os.environ.get('ORCH_USAGE_HOME') or os.path.join(user_home(), '.claude')


def state_dir(home=None):
    """Pacing state: $ORCH_USAGE_STATE, else CACHE/usage under the orch data root (`home` is accepted, not used)."""
    from .paths import cache_dir
    return os.environ.get('ORCH_USAGE_STATE') or os.path.join(cache_dir(), 'usage')


def _num(s):
    if s == '-':
        return None
    v = float(s)
    if v != v or v < 0:
        raise ValueError(s)
    return v


def _id8(tok):
    return bool(tok) and len(tok) == 8 and all(c in '0123456789abcdef-' for c in tok) and tok != '-' * 8


def _acct(tok):
    """The log's 7th field -> account key, or None (untagged: '-', absent or malformed). A key is `<acct8>.<org8>`, org8 = '-'
    when the organization was unreadable; the old form, `<acct8>` alone, is still read (it equals no new key)."""
    if not tok:
        return None
    head, dot, org = tok.partition('.')
    if not _id8(head):
        return None
    if dot and not (_id8(org) or org == '-'):
        return None
    return tok


def account_key(account_uuid, org_uuid):
    """The key for an oauthAccount's accountUuid and organizationUuid (either may be anything): '<acct8>.<org8|->', or None
    when the account id is not a string of at least 8 valid chars. The one place that builds a key on the Python side."""
    if not isinstance(account_uuid, str):
        return None
    head = account_uuid[:8]
    if not _id8(head):
        return None
    org = org_uuid[:8] if isinstance(org_uuid, str) and _id8(org_uuid[:8]) else '-'
    return head + '.' + org


def load_log(home, with_acct=False):
    """The sample log: '<epoch> <p5> <reset5> <p7> <reset7> <sid> [<acct>]', '-' = unknown; malformed lines skipped.
    6 fields = untagged. with_acct appends the account (or None) to every sample: (t, p5, r5, sid, acct), (t, p7, r7, acct)."""
    s5, s7 = [], []
    try:
        fh = open(os.path.join(home, '.statusline-usage-log'), encoding='utf-8', errors='replace')
    except OSError:
        return s5, s7
    with fh:
        for line in fh:
            parts = line.split()
            if len(parts) not in (6, 7) or not parts[0].isdigit():
                continue
            try:
                t = float(parts[0])
                p5, r5, p7, r7 = (_num(x) for x in parts[1:5])
            except ValueError:
                continue
            sid = None if parts[5] == '-' else parts[5]
            extra = (_acct(parts[6] if len(parts) == 7 else None),) if with_acct else ()
            if p5 is not None and r5 is not None:
                s5.append((t, p5, r5, sid) + extra)
            if p7 is not None and r7 is not None:
                s7.append((t, p7, r7) + extra)
    return s5, s7


LEGACY_MATCH = (120, 10)   # a log line within [t - 120, t + 10] of a legacy sample can be the same render


def _drop_other_account(legacy, others):
    """Legacy samples minus those matching a log sample of another account: same value, log line within LEGACY_MATCH.
    others = sorted [(t, p)] of that kind from other accounts' lines."""
    if not others or not legacy:
        return legacy
    ts = [o[0] for o in others]
    out = []
    for s in legacy:
        lo = bisect.bisect_left(ts, s[0] - LEGACY_MATCH[0])
        hi = bisect.bisect_right(ts, s[0] + LEGACY_MATCH[1])
        if not any(abs(o[1] - s[1]) < 0.01 for o in others[lo:hi]):
            out.append(s)
    return out


def load_account(home):
    """The logged-in account key (account_key) from oauthAccount in the .claude.json beside H (~/.claude -> ~/.claude.json),
    or None when the file, the key or the account id is missing or invalid. An unreadable organization gives '<acct8>.-'.
    Never raises."""
    try:
        with open(os.path.join(os.path.dirname(os.path.abspath(home)), '.claude.json'), encoding='utf-8') as fh:
            d = json.load(fh)
        o = d.get('oauthAccount') if isinstance(d, dict) else None
        u, org = (o.get('accountUuid'), o.get('organizationUuid')) if isinstance(o, dict) else (None, None)
    except (OSError, ValueError, AttributeError):
        return None
    return account_key(u, org)


def by_account(log5, log7, legacy5, legacy7, current=None):
    """Pure. Apply the account rule (module docstring) to log samples carrying a trailing acct and to legacy samples.
    current = the logged-in account (load_account), or None to fall back to the newest log line's tag.
    -> (acct, log5, log7, legacy5, legacy7): acct is None when nothing is filtered (no tagged line in the log, or no
    current account and the newest line is untagged); the log lists come back without the acct element, in compute()'s shapes."""
    ev = sorted([(s[0], s[-1]) for s in log5] + [(s[0], s[-1]) for s in log7], key=lambda e: e[0])
    if current is not None and any(a is not None for _, a in ev):
        acct = current
    else:
        acct = ev[-1][1] if ev else None
    if acct is None:
        return None, [s[:-1] for s in log5], [s[:-1] for s in log7], legacy5, legacy7
    mine = [i for i, (_, a) in enumerate(ev) if a == acct]
    t0 = float('inf')                  # no line of this account yet: no untagged or legacy sample is known to be its
    if mine:
        for t, a in reversed(ev[:mine[-1] + 1]):   # back from its newest line to another account's; untagged don't break it
            if a is not None and a != acct:
                break
            if a == acct:
                t0 = t
    keep = lambda s: s[-1] == acct or (s[-1] is None and s[0] >= t0)
    # A legacy sample carries the reset file's value at read time: when another account's log line from the same render
    # has the same value, it is that account's stale view and must not set this account's high-water.
    o5 = sorted((s[0], s[1]) for s in log5 if s[-1] not in (None, acct))
    o7 = sorted((s[0], s[1]) for s in log7 if s[-1] not in (None, acct))
    return (acct, [s[:-1] for s in log5 if keep(s)], [s[:-1] for s in log7 if keep(s)],
            _drop_other_account([s for s in legacy5 if s[0] >= t0], o5),
            _drop_other_account([s for s in legacy7 if s[0] >= t0], o7))


def _read_reset(path):
    try:
        with open(path, encoding='utf-8') as fh:
            v = fh.read().strip()
        return float(v) if v.isdigit() else None
    except OSError:
        return None


def _read_pairs(path):
    out = []
    try:
        fh = open(path, encoding='utf-8', errors='replace')
    except OSError:
        return out
    with fh:
        for line in fh:
            parts = line.split()
            if len(parts) < 2 or not parts[0].isdigit():
                continue
            try:
                out.append((float(parts[0]), _num(parts[1])))
            except ValueError:
                continue
    return [(t, p) for t, p in out if p is not None]


def load_legacy(home, now):
    """The legacy statusline caches. A sample gets the reset file's value only when that reset is in the future
    and the sample is inside its window; a past reset is kept only to detect a rolled window."""
    s5, s7 = [], []
    for kind, span, dst in (('5h', WINDOW, s5), ('7d', WEEK, s7)):
        reset = _read_reset(os.path.join(home, '.statusline-reset-' + kind))
        if reset is None:
            continue
        for t, p in _read_pairs(os.path.join(home, '.statusline-ratelimit-' + kind)):
            if t < reset - span:
                continue
            if kind == '5h':
                dst.append((t, p, reset, None))
            elif reset > now:
                dst.append((t, p, reset))
    return s5, s7


def drop_stale_legacy(log5, legacy5):
    """Legacy samples (5h and 7d) carry the reset file's value at read time, not their own. Drop one when the log has a line
    with the same p5 from the same render span (the log's heartbeat dedup is <= 60 s, and the statusline can write the
    log before a slow token walk and the legacy cache after it) whose own reset is a different window: that render was
    a stale view of another window, so it must not set this window's high-water. A log line from the same window, or
    no log line at all, keeps the legacy sample (the R1.4 union)."""
    if not log5 or not legacy5:
        return legacy5
    lt = sorted(log5, key=lambda s: s[0])
    ts = [s[0] for s in lt]
    out = []
    for s in legacy5:
        t, p, r = s[0], s[1], s[2]
        lo = bisect.bisect_left(ts, t - LEGACY_MATCH[0])
        hi = bisect.bisect_right(ts, t + LEGACY_MATCH[1])
        if any(abs(x[1] - p) < 0.01 and abs(x[2] - r) > GROUP for x in lt[lo:hi]):
            continue
        out.append(s)
    return out


def _ep(ts):
    try:
        return datetime.datetime.fromisoformat(ts.replace('Z', '+00:00')).timestamp()
    except (AttributeError, ValueError):
        return None


def transcripts(home):
    root = os.path.join(home, 'projects')
    return glob.glob(os.path.join(root, '*', '*.jsonl')) + \
        glob.glob(os.path.join(root, '*', '*', 'subagents', '*.jsonl'))


def _parse_line(line, path, since, key, out):
    """One transcript line -> out[rid] = Req when it is an assistant request with t >= since."""
    if '"usage"' not in line or '"assistant"' not in line:
        return
    try:
        d = json.loads(line)
    except ValueError:
        return
    if not isinstance(d, dict) or d.get('type') != 'assistant':
        return
    m = d.get('message') or {}
    u = m.get('usage') if isinstance(m, dict) else None
    if not isinstance(u, dict):
        return
    t = _ep(d.get('timestamp'))
    if t is None or t < since:
        return
    cc = u.get('cache_creation') or {}
    w5 = cc.get('ephemeral_5m_input_tokens', 0) or 0
    w1 = cc.get('ephemeral_1h_input_tokens', 0) or 0
    if not cc:
        w5 = u.get('cache_creation_input_tokens', 0) or 0
    rid = d.get('requestId') or m.get('id') or '%s@%s' % (path, t)
    out[rid] = Req(t, m.get('model'), u.get('input_tokens', 0) or 0, w5, w1,
                   u.get('cache_read_input_tokens', 0) or 0, u.get('output_tokens', 0) or 0, key)


def parse_transcript(path, since, key):
    """-> {rid: Req} of assistant requests with t >= since (last entry per requestId wins)."""
    out = {}
    with open(path, encoding='utf-8', errors='replace') as fh:
        for line in fh:
            _parse_line(line, path, since, key, out)
    return out


def _pid_alive_nt(pid):
    """Windows: os.kill(pid, 0) would terminate the process, so ask the kernel instead."""
    import ctypes
    k32 = ctypes.windll.kernel32
    h = k32.OpenProcess(0x1000, False, int(pid))   # PROCESS_QUERY_LIMITED_INFORMATION
    if not h:
        return ctypes.GetLastError() == 5   # ERROR_ACCESS_DENIED: it exists
    try:
        code = ctypes.c_ulong()
        return bool(k32.GetExitCodeProcess(h, ctypes.byref(code))) and code.value == 259   # STILL_ACTIVE
    finally:
        k32.CloseHandle(h)


def pid_alive(pid):
    if os.name == 'nt':
        try:
            return int(pid) > 0 and _pid_alive_nt(pid)
        except (OSError, ValueError, OverflowError, TypeError, AttributeError):
            return False
    try:
        os.kill(int(pid), 0)
    except PermissionError:
        return True
    except (OSError, ValueError, OverflowError, TypeError):
        return False
    return True


START_SLACK = 2   # s: `ps etime` has 1 s resolution, and the epoch is written just after the process starts


def _etime_sec(v):
    """`ps -o etime=` ([[dd-]hh:]mm:ss) -> seconds, or None."""
    try:
        d, _, hms = v.strip().rpartition('-')
        parts = [int(x) for x in hms.split(':')]
        if not 1 <= len(parts) <= 3:
            return None
        sec = 0
        for x in parts:
            sec = sec * 60 + x
        return sec + (int(d) * 86400 if d else 0)
    except ValueError:
        return None


PS_UNKNOWN = object()   # proc_start(): `ps` could not be read -- not the same as "not running"


def _nt_open(pid):
    """Windows: a PROCESS_QUERY_LIMITED_INFORMATION handle (enough for both readers below), or None."""
    import ctypes
    k32 = ctypes.windll.kernel32
    k32.OpenProcess.restype = ctypes.c_void_p
    h = k32.OpenProcess(0x1000, False, int(pid))
    return (k32, h) if h else (k32, None)


def _nt_proc_start(pid):
    """Windows: the process's creation time (epoch s, 100 ns resolution, from GetProcessTimes), or None when it
    cannot be read. Windows has no `ps -o etime`; the kernel gives the same fact directly."""
    import ctypes
    k32, h = _nt_open(pid)
    if not h:
        return None
    try:
        times = [ctypes.c_ulonglong() for _ in range(4)]   # creation, exit, kernel, user (FILETIME as one 64-bit value)
        k32.GetProcessTimes.argtypes = [ctypes.c_void_p] + [ctypes.c_void_p] * 4
        if not k32.GetProcessTimes(ctypes.c_void_p(h), *[ctypes.byref(t) for t in times]):
            return None
        return times[0].value / 1e7 - 11644473600.0   # FILETIME counts 100 ns since 1601-01-01
    finally:
        k32.CloseHandle(ctypes.c_void_p(h))


def _nt_cmdline(pid):
    """Windows: the process's command line (NtQueryInformationProcess, ProcessCommandLineInformation, Windows 8.1+),
    or None when it cannot be read -- the counterpart of `ps -o command=`."""
    import ctypes
    k32, h = _nt_open(pid)
    if not h:
        return None
    try:
        ntdll = ctypes.windll.ntdll
        ntdll.NtQueryInformationProcess.argtypes = [ctypes.c_void_p, ctypes.c_int, ctypes.c_void_p, ctypes.c_ulong,
                                                    ctypes.POINTER(ctypes.c_ulong)]
        ntdll.NtQueryInformationProcess.restype = ctypes.c_long
        need = ctypes.c_ulong(0)
        ntdll.NtQueryInformationProcess(ctypes.c_void_p(h), 60, None, 0, ctypes.byref(need))
        if not 0 < need.value <= 1 << 20:
            return None
        buf = ctypes.create_string_buffer(need.value)
        if ntdll.NtQueryInformationProcess(ctypes.c_void_p(h), 60, buf, need, ctypes.byref(need)) != 0:
            return None

        class UnicodeString(ctypes.Structure):
            _fields_ = [('Length', ctypes.c_ushort), ('MaximumLength', ctypes.c_ushort), ('Buffer', ctypes.c_void_p)]
        us = UnicodeString.from_buffer(buf)
        if not us.Buffer or us.Length > need.value:
            return None
        return ctypes.wstring_at(us.Buffer, us.Length // 2)
    finally:
        k32.CloseHandle(ctypes.c_void_p(h))


ProcFact = collections.namedtuple('ProcFact', 'start stat tty')   # stat, tty: str from `ps`, or None when not read


def proc_facts(pids, timeout=5):
    """{pid: ProcFact(start epoch, STAT, tty)} for the live pids among `pids`, from one `ps -o pid=,etime=,stat=,tty=`
    run (locale-free; 1 s resolution). `stat` and `tty` are None for a pid whose row did not carry them (an old or odd
    `ps`) and on Windows (the kernel's creation time only). {} when none of them is alive; None when `ps` is unusable
    (missing, fails, times out, or lists none of the live pids) -- callers then fall back to `pid_alive`, so a degraded
    reader never reads a live pid as dead."""
    live = sorted(set(int(p) for p in pids if pid_alive(p)))
    if not live:
        return {}
    if os.name == 'nt':
        res = {}
        for p in live:
            try:
                s = _nt_proc_start(p)
            except Exception:   # OSError, ctypes.ArgumentError, ...: unreadable, as a failed `ps`
                s = None
            if s is not None:
                res[p] = ProcFact(s, None, None)
        return res or None
    try:
        out = subprocess.run(['ps', '-o', 'pid=,etime=,stat=,tty=', '-p', ','.join(map(str, live))],
                             stdout=subprocess.PIPE, stderr=subprocess.DEVNULL, encoding='utf-8', errors='replace',
                             timeout=timeout, env=dict(os.environ, LC_ALL='C')).stdout
    except (OSError, subprocess.SubprocessError):
        return None
    now, res = time.time(), {}
    for row in out.splitlines():
        f = row.split()
        if len(f) >= 2 and f[0].isdigit() and int(f[0]) in live:
            sec = _etime_sec(f[1])
            if sec is not None:
                full = len(f) == 4   # any other width: STAT and TTY are not told apart, so not read
                res[int(f[0])] = ProcFact(now - sec, f[2] if full else None, f[3] if full else None)
    return res or None


def proc_starts(pids, timeout=5):
    """{pid: start epoch} for the live pids among `pids` (see proc_facts). {} when none of them is alive; None when
    `ps` is unusable."""
    facts = proc_facts(pids, timeout=timeout)
    return None if facts is None else dict((p, f.start) for p, f in facts.items())


def proc_start(pid):
    """Start epoch of a live pid; None when it is not running; PS_UNKNOWN when `ps` could not be read."""
    try:
        starts = proc_starts([pid])
        return PS_UNKNOWN if starts is None else starts.get(int(pid))
    except (ValueError, TypeError, OverflowError):
        return None


def started_by(start, epoch):
    """A pid recorded as running at `epoch` is still that process only if it started by then: a pid reused after
    the recorded process died always starts later. Unknown start -> False."""
    return start is not None and start <= epoch + START_SLACK


def _registry_epoch(d):
    v = d.get('startedAt')
    return v / 1000.0 if isinstance(v, (int, float)) and not isinstance(v, bool) and v > 0 else None


def live_sessions(home):
    """Session ids with a live pid in H/sessions/*.json; None when the registry is missing or unparsable.
    An entry with `startedAt` counts only while its pid's process started by then (pid reuse); without it, pid liveness."""
    ents, parsed = [], False
    for p in glob.glob(os.path.join(home, 'sessions', '*.json')):
        try:
            with open(p, encoding='utf-8') as fh:
                d = json.load(fh)
        except (OSError, ValueError):
            continue
        if not isinstance(d, dict) or 'sessionId' not in d:
            continue
        parsed = True
        try:
            ents.append((d['sessionId'], int(d.get('pid')), _registry_epoch(d)))
        except (ValueError, TypeError, OverflowError):
            continue
    starts = proc_starts([pid for _, pid, ep in ents if ep is not None])
    ids = set(sid for sid, pid, ep in ents
              if (started_by(starts.get(pid), ep) if ep is not None and starts is not None else pid_alive(pid)))
    return ids if parsed else None


def registry_epoch(home, pid):
    """startedAt (epoch s) of the registry entry for `pid`, else None."""
    try:
        with open(os.path.join(home, 'sessions', '%d.json' % int(pid)), encoding='utf-8') as fh:
            d = json.load(fh)
        return _registry_epoch(d) if isinstance(d, dict) and str(d.get('pid')) == str(int(pid)) else None
    except (OSError, ValueError, TypeError, OverflowError):
        return None


def claude_pid_live(home, pid):
    """$CLAUDE_PID is our own (ancestor) session only if it started by our own start, and by its registry
    startedAt when there is one: a reused pid starts after the session it replaced."""
    starts = proc_starts([pid, os.getpid()])
    if starts is None:
        return pid_alive(pid)   # `ps` unusable: pid liveness only (keeps the session in R)
    try:
        s = starts.get(int(pid))
    except (ValueError, TypeError, OverflowError):
        return False
    me = starts.get(os.getpid())
    if not started_by(s, me if me is not None else time.time()):
        return False
    ep = registry_epoch(home, pid)
    return ep is None or started_by(s, ep)


def _meta_finished(path):
    try:
        with open(path[:-len('.jsonl')] + '.meta.json', encoding='utf-8') as fh:
            return json.load(fh).get('finished') is True
    except (OSError, ValueError, AttributeError):
        return False


def scan(home, since):
    """-> (reqs, keys). Transcripts touched since `since`; requests deduped by requestId across files."""
    reg = live_sessions(home)
    reqs, keys = {}, {}
    for p in transcripts(home):
        try:
            if os.path.getmtime(p) < since:
                continue
        except OSError:
            continue
        sub = os.sep + 'subagents' + os.sep in p
        sid = p.split(os.sep)[-3] if sub else os.path.basename(p)[:-len('.jsonl')]
        alive = (not _meta_finished(p)) if sub else (reg is None or sid in reg)
        keys[p] = KeyInfo(sub, sid, alive, alive and reg is not None and sid in reg)
        try:
            reqs.update(parse_transcript(p, since, p))
        except OSError:
            continue
    return list(reqs.values()), keys


class Scanner:
    """Incremental scan() for a long-running wait: each transcript is read once and then only its new complete
    lines. Keyed by (path, inode); an inode change, size < offset, an mtime older than recorded, changed bytes
    just before the offset, or a `since` earlier than the file's first read -> that file is rescanned from 0."""
    TAIL = 64

    def __init__(self):
        self.files = {}

    def _read(self, p, f):
        with open(p, 'rb') as fh:
            if f['off']:
                back = min(self.TAIL, f['off'])
                fh.seek(f['off'] - back)
                if fh.read(back) != f['tail']:
                    return False
            data = fh.read()
        end = data.rfind(b'\n') + 1   # complete lines only; a half-written last line waits for the next poll
        if end:
            for line in data[:end].decode('utf-8', 'replace').splitlines(True):
                _parse_line(line, p, f['floor'], p, f['reqs'])
            f['off'] += end
            f['tail'] = (f['tail'] + data[:end])[-self.TAIL:]
        return True

    def scan(self, home, since):
        reg = live_sessions(home)
        reqs, keys, seen = {}, {}, set()
        for p in transcripts(home):
            try:
                stt = os.stat(p)
            except OSError:
                continue
            if stt.st_mtime < since:
                continue
            sub = os.sep + 'subagents' + os.sep in p
            sid = p.split(os.sep)[-3] if sub else os.path.basename(p)[:-len('.jsonl')]
            alive = (not _meta_finished(p)) if sub else (reg is None or sid in reg)
            keys[p] = KeyInfo(sub, sid, alive, alive and reg is not None and sid in reg)
            f = self.files.get(p)
            for attempt in (0, 1):
                if f is None or attempt or f['ino'] != stt.st_ino or stt.st_size < f['off'] \
                        or stt.st_mtime < f['mtime'] or since < f['floor']:
                    f = {'ino': stt.st_ino, 'off': 0, 'tail': b'', 'mtime': stt.st_mtime, 'floor': since, 'reqs': {}}
                try:
                    ok = self._read(p, f)
                except OSError:
                    f = None
                    break
                if ok:
                    break
            if f is None:
                self.files.pop(p, None)
                continue
            f['mtime'] = stt.st_mtime
            self.files[p] = f
            seen.add(p)
            for rid, r in f['reqs'].items():
                if r.t >= since:
                    reqs[rid] = r
        for p in list(self.files):
            if p not in seen:
                del self.files[p]
        return list(reqs.values()), keys


def load_k(state):
    try:
        with open(os.path.join(state, 'k.json'), encoding='utf-8') as fh:
            d = json.load(fh)
        return d if isinstance(d, dict) else {}
    except (OSError, ValueError):
        return {}


def k_for(k_hist, acct):
    """The k history one run uses: the top-level entry (untagged), or that account's by_acct entry ({} when new)."""
    if acct is None:
        return k_hist
    by = k_hist.get('by_acct')
    e = by.get(acct) if isinstance(by, dict) else None
    return e if isinstance(e, dict) else {}


def save_k(state, k_hist, persist, acct=None):
    """Record (r5, k) for the trailing distribution; atomic; failures are silent (state is never required).
    k_hist is the whole k.json; a tagged run writes only its by_acct entry, an untagged one only the top level."""
    r5, k = persist
    mine = k_for(k_hist, acct)
    wins = [w for w in (mine.get('windows') or []) if isinstance(w, list) and len(w) == 2 and abs(w[0] - r5) > GROUP]
    wins.append([r5, round(k, 4)])
    wins = sorted(wins)[-K_TRAIL:]
    entry = {'k': round(k, 4), 'windows': wins}
    if acct is None:
        data = dict(k_hist, **entry)
    else:
        by = k_hist.get('by_acct')
        data = dict(k_hist, by_acct=dict(by if isinstance(by, dict) else {}, **{acct: entry}))
    if data == k_hist:
        return
    try:
        os.makedirs(state, exist_ok=True)
        fd, tmp = tempfile.mkstemp(prefix='.k.json.tmp-', dir=state)
        with os.fdopen(fd, 'w', encoding='utf-8', newline='\n') as fh:
            json.dump(data, fh)
        os.replace(tmp, os.path.join(state, 'k.json'))
    except OSError:
        pass


def estimate(home=None, state=None, now=None, line=None, warn=None, session=None, scanner=None):
    """Load everything, compute, persist k. May raise; callers that must not raise use safe_estimate()."""
    import time
    home = home or home_dir()
    state = state or state_dir(home)
    now = time.time() if now is None else now
    a5, a7 = load_log(home, with_acct=True)
    b5, b7 = load_legacy(home, now)
    acct, a5, a7, b5, b7 = by_account(a5, a7, b5, b7, current=load_account(home))
    s5, s7 = a5 + drop_stale_legacy(a5, b5), a7 + drop_stale_legacy(a7, b7)
    r5, rolled = _window(s5, now)
    ws = (max(r5, now - WINDOW) if rolled else r5 - WINDOW) if r5 else now
    since = min(ws, now - IDLE_MAX) - 60
    reqs, keys = scanner.scan(home, since) if scanner else scan(home, since)
    k_hist = load_k(state)
    if session is None:
        session = os.environ.get('CLAUDE_CODE_SESSION_ID') or None
    if session and os.environ.get('CLAUDE_PID') and claude_pid_live(home, os.environ['CLAUDE_PID']):
        keys = dict((p, KeyInfo(False, v.sid, True, True) if (not v.sub and v.sid == session) else v)
                    for p, v in keys.items())
    e = compute(s5, s7, reqs, keys, now, k_for(k_hist, acct), line, warn, session)
    if e.persist:
        save_k(state, k_hist, e.persist, acct)
    return e


def safe_estimate(**kw):
    try:
        return estimate(**kw)
    except Exception as exc:  # never raises: a crash must not read as WARN/STALE
        return unknown(type(exc).__name__)


# -- wait: pidfile, check-ins, refresh, the loop ----------------------------------------------------

DEGRADED_SEC = 600     # UNKNOWN (or k_src=none with a stale anchor) this long mid-wait -> exit 4
PAUSE_CAP = 5 * 3600 + 600
CHECKIN_LADDER = (30, 60, 120, 120)   # minutes; at most len() CHECKINs per open spawn
FINAL_STATES = ('done', 'blocked', 'failed')
FINAL_FIRST_MIN = 5                   # a final row with no `orch return` is first reported after this long
REFRESH_EVERY = 600
REFRESH_VERDICT = 120
REFRESH_OFF = 86400
REFRESH_WARM = 3000
EXIT = {'ARMED': 0, 'STOP': 2, 'UNKNOWN': 4, 'RESET': 10, 'CHECKIN': 11, 'REFRESH': 12, 'ENDED': 13}


def wait_key(repo=None, slug=None, sid=None):
    return '%s__%s' % (repo, slug) if repo else 'session-%s' % (sid or '-')


def pidfile_path(state, key):
    return os.path.join(state, 'wait-%s.pid' % key)


def read_pidfile(path):
    """-> (pid, owner, sid, launch) or None; owner/sid '-' when unknown (also for a bare-pid file)."""
    try:
        with open(path, encoding='utf-8') as fh:
            parts = fh.read().split()
        pid = int(parts[0])
    except (OSError, ValueError, IndexError):
        return None
    parts += ['-'] * (4 - len(parts))
    return pid, parts[1], parts[2], parts[3]


def _argv_is_wait(cmd):
    t = cmd.split()
    return any(a == 'usage' and b == 'wait' for a, b in zip(t, t[1:]))


def is_wait_proc(pid, launch='-'):
    """pid is alive, its argv has the adjacent tokens `usage wait`, and (when the pidfile's launch epoch is known)
    the process started by that launch -- a pid reused after a left-behind pidfile starts later."""
    if not pid_alive(pid):
        return False
    if os.name == 'nt':
        try:
            cmd = _nt_cmdline(pid)
        except Exception:
            return True   # command line unreadable: pid liveness only
        if cmd is None:
            return pid_alive(pid)   # unreadable (or it just exited), as a live pid `ps` doesn't list
    else:
        cmd = _ps_command(pid)
        if cmd is None:
            return True   # `ps` unusable: pid liveness only
        if cmd is False:
            return False
    if not cmd.strip():
        return pid_alive(pid)   # a live pid `ps` doesn't list: `ps` unusable (or it just exited)
    if not _argv_is_wait(cmd):
        return False
    if launch in (None, '-'):
        return True   # bare-pid file: argv only
    try:
        epoch = float(launch)
    except ValueError:
        return False
    s = proc_start(pid)
    return True if s is PS_UNKNOWN else started_by(s, epoch)


def _ps_command(pid):
    """`ps -o command=` of pid; None when `ps` is unusable, False for a pid that is not a number."""
    try:
        return subprocess.run(['ps', '-o', 'command=', '-p', str(int(pid))], stdout=subprocess.PIPE,
                              stderr=subprocess.DEVNULL, encoding='utf-8', errors='replace', timeout=5,
                              env=dict(os.environ, LC_ALL='C')).stdout
    except (OSError, subprocess.SubprocessError):
        return None
    except (ValueError, TypeError, OverflowError):
        return False


def wait_armed(state, key):
    """pid of a live `usage wait` holding STATE/wait-<key>.pid, else None (owner not checked)."""
    rec = read_pidfile(pidfile_path(state, key))
    return rec[0] if rec and is_wait_proc(rec[0], rec[3]) else None


def _write_atomic(path, text):
    d = os.path.dirname(path)
    os.makedirs(d, exist_ok=True)
    fd, tmp = tempfile.mkstemp(prefix='.' + os.path.basename(path) + '.tmp-', dir=d)
    try:
        with os.fdopen(fd, 'w', encoding='utf-8', newline='\n') as fh:
            fh.write(text)
        os.replace(tmp, path)
    except BaseException:
        try:
            os.unlink(tmp)
        except OSError:
            pass
        raise


def _load_json(path):
    try:
        with open(path, encoding='utf-8') as fh:
            d = json.load(fh)
        return d if isinstance(d, dict) else {}
    except (OSError, ValueError):
        return {}


def _append_jsonl(path, rec):
    try:
        os.makedirs(os.path.dirname(path), exist_ok=True)
        with open(path, 'a', encoding='utf-8', newline='\n') as fh:
            fh.write(json.dumps(rec, sort_keys=True) + '\n')
    except OSError:
        pass


def _min_ts(ts):
    """A minute-resolution task-file timestamp -> epoch at the END of that minute (so check-ins are never early)."""
    from . import flow
    t = flow.ts_epoch(ts)
    return None if t is None else t + 59


def task_state(task_dir):
    """task_state of status.md, or None when missing/unreadable."""
    if not task_dir:
        return None
    try:
        from . import status as st
        v = st.Status.load(os.path.join(task_dir, 'status.md')).get('task_state')
        return v.split()[0] if v else None
    except Exception:
        return None


LOG_RE = None


def _log_activity(task_dir):
    """{role: epoch of its latest log.md line}."""
    import re
    global LOG_RE
    LOG_RE = LOG_RE or re.compile(r'^- (\d{4}-\d\d-\d\dT\d\d:\d\dZ) ([^:\s]+):')
    out = {}
    try:
        with open(os.path.join(task_dir, 'log.md'), encoding='utf-8', errors='replace') as fh:
            for line in fh:
                m = LOG_RE.match(line)
                if m:
                    t = _min_ts(m.group(1))
                    if t is not None and t > out.get(m.group(2), 0):
                        out[m.group(2)] = t
    except OSError:
        pass
    return out


# -- the harness's own record of a spawn (driver transcript notices, subagent files) -------------------------------
# Claude Code writes a `queue-operation` `enqueue` line into the driver session's transcript for every task
# notification: `Agent "..." finished` (or failed/stopped) or `... is waiting on its own background work`, with the
# subagent's id (<task-id>) and, mostly, the tool-use id of the call that started or resumed it; and notices about the
# tasks a subagent itself started (a Monitor, a background Bash): an end carries that tool call's id, a Monitor event
# or expiry only the task's <task-id>, which the tool result that started it names. The subagent's own files sit under
# <transcript dir>/<sid>/subagents: `agent-<id>.meta.json` (agentType, toolUseId) and `agent-<id>.jsonl` (its
# transcript). A role can be left "waiting" for good (a harness-forced hand-back ends its run while only a Monitor is
# live, and nothing the Monitor does wakes it): a notice about its own task with the transcript untouched since is
# `job-ended`. A role woken after a notice (a message, its own task) reads as awake again; a final row from that
# notice's minute or earlier (rows have minute precision) is checked like an in_progress one until the role
# checkpoints. Internal formats: every miss reads "no signal".

FINISHED_GRACE_MIN = 2   # a `finished` notice with no `orch return` this long after it -> CHECKIN final=finished
HUNG_MIN = 20            # a running subagent whose transcript was not written for this long -> CHECKIN progress=hung
JOB_GRACE_MIN = 2        # a waiting role whose own job ended this long ago and did not wake -> CHECKIN final=job-ended
PARK_MAX_MIN = 360       # a final row is reported only after this long while the harness says `waiting`
WAKE_SLACK = 5           # seconds: a transcript written this much later than a notice means the role woke
AGENT_BEFORE, AGENT_AFTER = 120, 600   # a candidate's first record lies in [spawn - 120 s, spawn + 600 s]
AGENT_ID_PAT = '[a-z0-9]+'
TASK_WORD_PAT = r'\b[a-z0-9]{6,32}\b'   # a word of a tool result that may be a task id
SID_RE = None
TOOL_ID_RE = None
TASK_ID_RE = None
SUMMARY_RE = None
TASK_WORD_RE = None


class TranscriptTail(object):
    """The task notifications of one driver transcript: `latest` {tool-use id: (epoch, 'finished'|'waiting')} and
    `by_task` {task id: same} hold the latest Agent notice per id; `by_tool_other` and `by_task_other` {id: [epochs]}
    hold every other notice (a task's end, event or expiry) under its tool-use id and its task id. Read from the last
    offset on (only complete lines); the file shrinking starts over."""

    def __init__(self, path):
        self.path = path
        self._reset()

    def _reset(self):
        self.off, self.latest, self.by_task = 0, {}, {}
        self.by_tool_other, self.by_task_other = {}, {}

    def update(self):
        import re
        global TOOL_ID_RE, TASK_ID_RE, SUMMARY_RE
        TOOL_ID_RE = TOOL_ID_RE or re.compile(r'<tool-use-id>([^<\s]+)</tool-use-id>')
        TASK_ID_RE = TASK_ID_RE or re.compile(r'<task-id>([^<\s]+)</task-id>')
        SUMMARY_RE = SUMMARY_RE or re.compile(r'<summary>(.*?)</summary>', re.S)
        try:
            if os.path.getsize(self.path) < self.off:
                self._reset()
            with open(self.path, 'rb') as fh:
                fh.seek(self.off)
                data = fh.read()
        except OSError:
            return
        end = data.rfind(b'\n') + 1
        if not end:
            return
        self.off += end
        for line in data[:end].split(b'\n'):
            if b'"queue-operation"' not in line:
                continue
            try:
                rec = json.loads(line.decode('utf-8', 'replace'))
                c = rec.get('content')
                if rec.get('type') != 'queue-operation' or rec.get('operation') != 'enqueue' \
                        or not isinstance(c, str) or not c.startswith('<task-notification>'):
                    continue
                head = re.split(r'<(?:result|event)>', c, maxsplit=1)[0]   # a report or event text is not the header
                tid, task = TOOL_ID_RE.search(head), TASK_ID_RE.search(head)
                summ, t = SUMMARY_RE.search(head), _ep(rec.get('timestamp'))
            except (ValueError, AttributeError):
                continue
            if summ is None or t is None:
                continue
            if summ.group(1).startswith('Agent "'):
                waiting = summ.group(1).endswith('is waiting on its own background work')
                note = (t, 'waiting' if waiting else 'finished')
                if tid:
                    self.latest[tid.group(1)] = note
                if task:
                    self.by_task[task.group(1)] = note
            else:
                if tid:
                    self.by_tool_other.setdefault(tid.group(1), []).append(t)
                if task:
                    self.by_task_other.setdefault(task.group(1), []).append(t)

    def own_after(self, since, tool_ids, words):
        """The epochs, later than `since`, of the non-Agent notices whose tool-use id is in `tool_ids` or whose task id
        is in `words`."""
        return [t for table, ids in ((self.by_tool_other, tool_ids), (self.by_task_other, words))
                for key, times in table.items() if key in ids for t in times if t > since]

    def any_other_after(self, since):
        return any(times[-1] > since for table in (self.by_tool_other, self.by_task_other) for times in table.values())


def _first_record_epoch(path):
    try:
        with open(path, 'rb') as fh:
            d = json.loads(fh.readline().decode('utf-8', 'replace'))
        return _ep(d.get('timestamp'))
    except (OSError, ValueError, AttributeError):
        return None


def _last_turn(path, tail=256 * 1024):
    """The last assistant/user record of a subagent transcript, None when it cannot be read (no such record in the last
    `tail` bytes)."""
    try:
        with open(path, 'rb') as fh:
            size = fh.seek(0, 2)
            fh.seek(max(0, size - tail))
            data = fh.read()
        lines = data.split(b'\n')
        if size > tail:
            lines = lines[1:]   # the first line is cut
        for line in reversed(lines):
            if b'"assistant"' not in line and b'"user"' not in line:
                continue
            try:
                d = json.loads(line.decode('utf-8', 'replace'))
            except ValueError:
                continue   # a half-written last line
            if isinstance(d, dict) and d.get('type') in ('assistant', 'user'):
                return d
    except OSError:
        pass
    return None


def _pending_tool(path):
    """True when the last assistant/user record of a subagent transcript is an assistant message with a `tool_use`
    (a tool call still waiting for its result: a long command, a permission prompt, a nested agent), False when it is
    anything else, None when it cannot be read."""
    d = _last_turn(path)
    if d is None:
        return None
    c = d['message'].get('content') if isinstance(d.get('message'), dict) else None
    return d['type'] == 'assistant' and isinstance(c, list) and \
        any(isinstance(x, dict) and x.get('type') == 'tool_use' for x in c)


def _own_ids(path, cache):
    """-> (tool-use ids, words) of a subagent transcript: the ids of its `tool_use` blocks, and the task-id shaped words
    in the texts of its `tool_result` blocks. Read from the last offset on (complete lines only); the file shrinking
    starts over."""
    import re
    global TASK_WORD_RE
    TASK_WORD_RE = TASK_WORD_RE or re.compile(TASK_WORD_PAT)
    off, ids, words = cache.setdefault('own', {}).get(path) or (0, set(), set())
    with open(path, 'rb') as fh:
        if fh.seek(0, 2) < off:
            off, ids, words = 0, set(), set()
        fh.seek(off)
        data = fh.read()
    end = data.rfind(b'\n') + 1
    for line in data[:end].split(b'\n'):
        if b'"tool_use"' not in line and b'"tool_result"' not in line:
            continue
        try:
            d = json.loads(line.decode('utf-8', 'replace'))
            kind = d.get('type')
            for x in d['message']['content'] if kind in ('assistant', 'user') else []:
                if not isinstance(x, dict):
                    continue
                if kind == 'assistant' and x.get('type') == 'tool_use' and isinstance(x.get('id'), str):
                    ids.add(x['id'])
                elif kind == 'user' and x.get('type') == 'tool_result':
                    c = x.get('content')
                    for text in [c] if isinstance(c, str) else [p.get('text') for p in c or () if isinstance(p, dict)]:
                        if isinstance(text, str):
                            words.update(TASK_WORD_RE.findall(text))
        except (ValueError, AttributeError, KeyError, TypeError):
            continue
    cache['own'][path] = (off + end, ids, words)
    return ids, words


def _find_agent(subdir, base, spawn_ts, cache, peers=(), agent_id=None):
    """-> (toolUseId, transcript path) of the subagent this spawn started, else None: the agentType is orch:<base>
    (or orch-<base>) and its first record lies within [-120 s, +600 s] of the spawn; nearest wins, a tie is no
    signal. `peers` = the journal times of the task's other open spawns of the same base (parallel tracks): a
    candidate that also lies in one of their windows cannot be told apart, so it is no signal either. With `agent_id`
    (the spawn line's: a reused subagent) that agent's files are used directly, with no time window and no peers test;
    its toolUseId may then be None."""
    import re
    if agent_id is not None:
        if not isinstance(agent_id, str) or not re.fullmatch(AGENT_ID_PAT, agent_id):
            return None
        jl = os.path.join(subdir, 'agent-%s.jsonl' % agent_id)
        d = _load_json(os.path.join(subdir, 'agent-%s.meta.json' % agent_id))
        if d.get('agentType') not in ('orch:' + base, 'orch-' + base) or not os.path.isfile(jl):
            return None
        tid = d.get('toolUseId')
        return (tid if isinstance(tid, str) else None), jl
    metas = cache.setdefault('meta', {})
    cands = []
    for meta in glob.glob(os.path.join(glob.escape(subdir), '*.meta.json')):
        if meta not in metas:
            jl = meta[:-len('.meta.json')] + '.jsonl'
            t0 = _first_record_epoch(jl)
            if t0 is None:
                continue
            d = _load_json(meta)
            metas[meta] = (d.get('agentType'), d.get('toolUseId'), t0, jl)
        typ, tid, t0, jl = metas[meta]
        if typ not in ('orch:' + base, 'orch-' + base) or not isinstance(tid, str) or not tid:
            continue
        d = t0 - spawn_ts
        if -AGENT_BEFORE <= d <= AGENT_AFTER:
            if any(-AGENT_BEFORE <= t0 - p <= AGENT_AFTER for p in peers):
                return None
            cands.append((abs(d), tid, jl))
    cands.sort()
    if not cands or (len(cands) > 1 and cands[0][0] == cands[1][0]):
        return None
    return cands[0][1], cands[0][2]


def _harness_state(home, sid, role, spawn_ts, cache, peers=(), agent_id=None):
    import re
    global SID_RE
    cache.setdefault('parked', {}).pop(role, None)
    SID_RE = SID_RE or re.compile(r'^[A-Za-z0-9_.-]+$')
    if not sid or not SID_RE.match(sid) or spawn_ts is None:
        return None, None
    tp = cache.get('sid_path')
    if not tp or not os.path.exists(tp):
        hits = glob.glob(os.path.join(glob.escape(home), 'projects', '*', sid + '.jsonl'))
        tp = cache['sid_path'] = hits[0] if len(hits) == 1 else None
    if not tp:
        return None, None
    agent = _find_agent(os.path.join(os.path.dirname(tp), sid, 'subagents'), role.split(':')[0], spawn_ts, cache, peers,
                        agent_id)
    if not agent:
        return None, None
    tail = cache.setdefault('tails', {}).get(tp)
    if tail is None:
        tail = cache['tails'][tp] = TranscriptTail(tp)
    tail.update()
    tid, jl = agent
    aid = os.path.basename(jl)[len('agent-'):-len('.jsonl')]
    notes = [n for n in (tail.latest.get(tid), tail.by_task.get(aid)) if n]
    note = max(notes, key=lambda n: n[0]) if notes else None
    if note and agent_id is not None:
        # a reused agent has notices of its earlier work: none from before the spawn's minute, nor one of that minute
        # that its transcript was written after
        if note[0] < spawn_ts - 59 or (note[0] <= spawn_ts and os.path.getmtime(jl) > note[0] + WAKE_SLACK):
            note = None
    if note and note[0] >= spawn_ts - AGENT_BEFORE:
        mtime = os.path.getmtime(jl)
        woke = mtime > note[0] + WAKE_SLACK
        cache['parked'][role] = (aid, note[0])
        if note[1] == 'finished':
            # the harness also appends untimed records to a finished transcript hours later: a wake is a newer turn
            if not woke or (_ep((_last_turn(jl) or {}).get('timestamp')) or 0) <= note[0] + WAKE_SLACK:
                return note[1], note[0]
        else:
            own =tail.own_after(note[0], *_own_ids(jl, cache)) if tail.any_other_after(note[0]) else []
            if own and mtime <= min(own) + WAKE_SLACK and not (woke and _pending_tool(jl)):
                return 'job-ended', min(own)
            if not own and not woke:
                return 'waiting', note[0]
    pending = _pending_tool(jl)
    if pending is None:
        return None, None
    try:
        return ('busy' if pending else 'running'), os.path.getmtime(jl)
    except OSError:
        return None, None


def harness_state(home, sid, role, spawn_ts, cache, peers=(), agent_id=None):
    """-> ('finished'|'waiting'|'job-ended'|'running'|'busy'|None, since_ts) for the spawn of `role` journaled at
    `spawn_ts`: what the newest task notice for its subagent says (since = the notice's time). A `waiting` notice with
    a later notice about one of the agent's own tasks (TranscriptTail.own_after: an end, event or expiry), and its
    transcript not written after that one (WAKE_SLACK), is 'job-ended' (since = the earliest such notice) unless the
    role has woken and is in a tool call. Otherwise it is 'waiting' only while the transcript is not written after the
    `waiting` notice, and 'finished' unless the transcript has a newer turn (the role woke). With no notice, or once
    the role woke: 'running' (since = the transcript's last write) or 'busy' (the same, but its last record is a tool
    call still waiting for its result: a long command or a permission prompt, never hung). (None, None) when it cannot
    tell, and when `peers` (the journal times of other open spawns of the same base role) leave the subagent ambiguous.
    `agent_id` (the spawn line's) names the subagent directly. `cache` (a dict the caller keeps) holds the incremental
    transcript reads and, in cache['parked'][role], (agent id, newest notice time) whenever a notice of this spawn was
    read, woken or not. Never raises."""
    try:
        return _harness_state(home, sid, role, spawn_ts, cache, peers, agent_id)
    except Exception:
        return None, None


def due_checkin(task_dir, now, stamps, harness=None, parked=None):
    """-> (role, silent_min, interval_min, spawn_id, n, final, hung, waiting, job) for the earliest overdue open spawn,
    else None; `final` is the row's state when it is done/blocked/failed (no `orch return` followed), 'finished' or
    'job-ended' (below), else None; `waiting` is True for an in_progress ladder check-in of a spawn the harness reports
    waiting; `job` is parked[role] = (agent id, newest notice time: the waiting one) for final='job-ended', else None.
    `harness(role, spawn_epoch, peers, agent_id)` -> (state, since) (see harness_state), when given (`agent_id` is the
    spawn line's), and `parked`, the dict it fills (harness_state's cache['parked']):
    - an in_progress row whose spawn the harness reports `finished` FINISHED_GRACE_MIN ago with no `orch return` yields
      final='finished' (once per spawn, outside the ladder);
    - a row (in_progress or final) reported `job-ended` JOB_GRACE_MIN ago yields final='job-ended' (once per spawn and
      waiting notice, outside the ladder);
    - a final row is not reported while the harness says `waiting`, until PARK_MAX_MIN after the notice;
    - a stale final row (its minute no later than the spawn's or than that of the newest notice the role woke after,
      parked[role]: rows have minute precision, and a role sets its row seconds before its hand-back's notice) whose
      role the harness has `running` or `busy` is the old row of a resumed role: it gets the ladder's in_progress
      check-ins (final=None) and is reported as final once the role is HUNG_MIN silent outside a tool call or the
      ladder is used up. Every other final row is reported as below, whatever the harness says;
    - an in_progress `running` one whose subagent transcript is HUNG_MIN old yields hung=True (once per spawn, one of
      the ladder's check-ins, ahead of its time).
    A row is due only if `in_progress` (or final, see below) AND its role's latest journal `spawn` comes after its
    latest `return`. A final row is reported once, FINAL_FIRST_MIN minutes after it went final, whatever in_progress
    CHECKINs the spawn had before and outside their limit; the stamp's `final` flag stops a second one. A `waiting`
    row never is. The stamp keys `finished`, `final` and `job_ended` are separate; a stamp written without `finished`
    reads its `final` as both.
    Activity = spawn, the role's log.md lines, its row timestamp, journal `checkin`s since the spawn;
    the ladder base also counts this key's CHECKIN stamp, so a re-armed wait can't re-fire at once."""
    from . import flow
    from . import status as st
    try:
        rows = [(r, row) for r, row in st.Status.load(os.path.join(task_dir, 'status.md')).roles()
                if row.get('state') == 'in_progress' or row.get('state') in FINAL_STATES]
    except Exception:
        return None
    journal = flow.read_journal(task_dir)
    if not rows or not journal:
        return None
    logs = _log_activity(task_dir)
    open_idx = flow.open_spawns(journal)
    best = None
    for role, row in rows:
        i_s = open_idx.get(role)
        if i_s is None:
            continue
        t_spawn = _min_ts(journal[i_s].get('ts'))
        if t_spawn is None:
            continue
        spawn_id = '%s#%d' % (journal[i_s].get('ts'), i_s)
        jci = [_min_ts(r.get('ts')) for r in journal[i_s + 1:] if flow.kind_of(r) == 'checkin' and r.get('role') == role]
        jci = [t for t in jci if t is not None]
        stamp = stamps.get(role) if isinstance(stamps.get(role), dict) else {}
        if stamp.get('spawn') != spawn_id:
            stamp = {}
        n = max(len(jci), int(stamp.get('n') or 0))
        final = row.get('state') if row.get('state') in FINAL_STATES else None
        peers = [p for p in (_min_ts(journal[i].get('ts')) for r, i in open_idx.items()
                             if r != role and r.split(':')[0] == role.split(':')[0]) if p is not None] if harness else ()
        state, since = harness(role, t_spawn, peers, journal[i_s].get('agent_id')) if harness else (None, None)
        if state == 'finished' and not final and not stamp.get('finished', stamp.get('final')):
            due = since + FINISHED_GRACE_MIN * 60
            if now >= due and (best is None or due < best[0]):
                best = (due, role, int((now - since) // 60), FINISHED_GRACE_MIN, spawn_id, n, 'finished', False,
                        False, None)
            continue
        job = parked.get(role) if state == 'job-ended' and parked else None
        if job and stamp.get('job_ended') != job[1]:
            due = since + JOB_GRACE_MIN * 60
            if now >= due and (best is None or due < best[0]):
                best = (due, role, int((now - since) // 60), JOB_GRACE_MIN, spawn_id, n, 'job-ended', False, False, job)
            continue
        if final and (stamp.get('final') or (state == 'waiting' and now < since + PARK_MAX_MIN * 60)):
            continue
        t_row = _min_ts(row.get('ts', ''))
        t_wake = max([t_spawn] + ([parked[role][1]] if parked and parked.get(role) else []))
        # a stale row (from before the spawn or the notice the role woke after, t_wake) is an in_progress one. Its
        # minute is compared, not its end: a role sets its row seconds before its hand-back's notice, mostly in the
        # same minute
        if final and state in ('running', 'busy') and t_row is not None and n < len(CHECKIN_LADDER) and \
                not (state == 'running' and now >= since + HUNG_MIN * 60) and flow.ts_epoch(row['ts']) <= t_wake:
            final = None
        if not final and n >= len(CHECKIN_LADDER):
            continue
        if state == 'running' and not final and not stamp.get('hung'):
            due = since + HUNG_MIN * 60
            if now >= due and (best is None or due < best[0]):
                best = (due, role, int((now - since) // 60), HUNG_MIN, spawn_id, n + 1, None, True, False, None)
            if now >= due:
                continue
        acts = [t_spawn] + jci
        if logs.get(role, 0) >= t_spawn:
            acts.append(logs[role])
        if t_row is not None and t_row >= t_spawn:
            acts.append(t_row)
        last_act = max(acts)
        base = max([last_act] + ([float(stamp['last'])] if isinstance(stamp.get('last'), (int, float)) else []))
        minutes = FINAL_FIRST_MIN if final else CHECKIN_LADDER[n]
        interval = minutes * 60
        if now >= base + interval and (best is None or base + interval < best[0]):
            best = (base + interval, role, int((now - last_act) // 60), minutes, spawn_id, n if final else n + 1, final, False,
                    state == 'waiting' and not final, None)
    return best[1:] if best else None


def _wt_path(task_dir):
    """The task's worktree directory (status.md `worktree`), or None: no worktree or removed."""
    try:
        from . import status as st
        wt = st.clean_value('worktree', st.Status.load(os.path.join(task_dir, 'status.md')).get('worktree')).value
        return wt if os.path.isdir(wt) else None
    except Exception:
        return None


def _wt_head(task_dir):
    """HEAD sha of the task's worktree (status.md `worktree`), or None: no worktree, removed, or git unusable."""
    try:
        wt = _wt_path(task_dir)
        if wt is None:
            return None
        r = subprocess.run(['git', '-C', wt, 'rev-parse', 'HEAD'], stdout=subprocess.PIPE, stderr=subprocess.DEVNULL,
                           encoding='utf-8', errors='replace', timeout=10)
        sha = r.stdout.strip()
        return sha if r.returncode == 0 and sha else None
    except Exception:
        return None


# What the roles write besides commits and log.md lines. Orchestrator-only files (journal.jsonl, status.md,
# questions.md, briefs/, check-in stamps) are not in it: the orchestrator writing them says nothing about the role.
# The worktree's uncommitted state is left out on purpose: an implementer editing and re-running a failing test
# without committing or logging is the loop a check-in has to catch.
ACTIVITY_FILES = ('notes.md', 'review.md', 'security-review.md', 'plan.md', 'roadmap.md', 'plan-review.md')
ACTIVITY_GLOB = 'visual-*.md'
ACTIVITY_DIRS = ('sketches', 'guides', 'artifacts')
ACTIVITY_CAP = 2000         # most files stat-ed per walk (artifact trees)


def _task_activity_paths(task_dir):
    """Files a role's work shows in: the output files above and the output dirs, in the task dir and in each
    program milestone dir (m<NN>-*), sorted."""
    import glob
    roots = [task_dir] + sorted(d for d in glob.glob(os.path.join(glob.escape(task_dir), 'm[0-9][0-9]-*'))
                                if os.path.isdir(d))
    out = []
    for root in roots:
        for name in ACTIVITY_FILES:
            out.append(os.path.join(root, name))
        out.extend(sorted(glob.glob(os.path.join(glob.escape(root), ACTIVITY_GLOB))))
        for sub in ACTIVITY_DIRS:
            for dp, dns, fns in os.walk(os.path.join(root, sub)):
                dns.sort()
                out.extend(os.path.join(dp, f) for f in sorted(fns))
                if len(out) > ACTIVITY_CAP:
                    break
    return out[:ACTIVITY_CAP]


def _activity(task_dir):
    """-> (signature, newest): a digest of the task-dir output files above (path, size, mtime) and the latest mtime
    among them."""
    import hashlib
    h = hashlib.sha1()
    newest = 0.0
    for path in _task_activity_paths(task_dir):
        try:
            st_ = os.stat(path)
        except OSError:
            continue
        h.update(('\0%s\0%d\0%d' % (path, st_.st_size, st_.st_mtime_ns)).encode('utf-8', 'surrogateescape'))
        newest = max(newest, st_.st_mtime)
    return h.hexdigest(), newest


def _role_log_times(task_dir, role):
    """Epochs (end of minute) of `role`'s log.md lines, in file order; [] when unreadable."""
    import re
    global LOG_RE
    LOG_RE = LOG_RE or re.compile(r'^- (\d{4}-\d\d-\d\dT\d\d:\d\dZ) ([^:\s]+):')
    out = []
    try:
        with open(os.path.join(task_dir, 'log.md'), encoding='utf-8', errors='replace') as fh:
            for line in fh:
                m = LOG_RE.match(line)
                if m and m.group(2) == role:
                    t = _min_ts(m.group(1))
                    if t is not None:
                        out.append(t)
    except OSError:
        pass
    return out


def progress_since(task_dir, prev, spawn=None, role=None):
    """-> (progress, fields, streak): what a role did since its last check-in. In order: `commits` (the worktree
    HEAD moved), `log` (the role wrote new log.md lines: its `orch role --log` checkpoints), `files` (an output file
    it writes in the task dir changed: notes.md, review and plan files, visual and sketch/guide/artifact files),
    `none`, or `unknown` (no worktree, or no baseline yet). Uncommitted worktree edits are not progress.
    `prev` is its stamp for this spawn: `head`, `out` (the output-file signature), `log_n` (the role's log.md line
    count), `none_streak`; a stamp an older orch wrote lacks some of them and reads `unknown` once, as does the first
    check-in, which only records the baseline. `spawn` = (head, epoch) from the spawn's journal line: the first
    check-in's baseline when the stamp has none. Then `log` means more than one role line since the spawn (the first
    is its start checkpoint) and `files` that an output file was written since the spawn. `fields` are the stamp
    keys to store."""
    head, wt = _wt_head(task_dir), _wt_path(task_dir)
    streak = prev.get('none_streak') if isinstance(prev.get('none_streak'), int) else 0
    if head is None or wt is None:
        return 'unknown', {k: prev[k] for k in ('head', 'out', 'log_n') if k in prev}, streak
    sig, newest = _activity(task_dir)
    logs = _role_log_times(task_dir, role) if role else []
    fields = {'head': head, 'out': sig, 'log_n': len(logs)}
    base = prev.get('head')
    if not isinstance(base, str):
        if not spawn:
            return 'unknown', fields, 0
        if head != spawn[0]:
            return 'commits', fields, 0
        if sum(1 for t in logs if t >= spawn[1]) > 1:
            return 'log', fields, 0
        return ('files', fields, 0) if newest >= spawn[1] else ('none', fields, streak + 1)
    if head != base:
        return 'commits', fields, 0
    old_out, old_n = prev.get('out'), prev.get('log_n')
    if not isinstance(old_out, str) or not isinstance(old_n, int):
        return 'unknown', fields, streak
    if len(logs) > old_n:
        return 'log', fields, 0
    return ('files', fields, 0) if sig != old_out else ('none', fields, streak + 1)


class Wait:
    """One `usage wait`. Every collaborator is injectable (tests drive it with a fake clock and estimates)."""

    def __init__(self, state, key, est_fn, task_dir=None, owner=None, sid=None, interval=30.0, max_sec=21600.0,
                 until_reset=False, refresh=False, clock=None, sleep=None, pid=None, alive=None, is_wait=None,
                 home=None):
        import time
        self.home, self._hcache = home, {}
        self.state, self.key, self.est_fn, self.task_dir = state, key, est_fn, task_dir
        self.owner, self.sid = owner, sid
        self.interval, self.max_sec, self.until_reset, self.refresh = interval, max_sec, until_reset, refresh
        self.clock = clock or time.time
        self.sleep = sleep or time.sleep
        self.pid = os.getpid() if pid is None else pid
        self.alive = alive or self._owner_alive
        self.is_wait = is_wait or is_wait_proc
        self._owner_start = None
        self.pidfile = pidfile_path(state, key)
        self.held = False

    # -- output
    @staticmethod
    def line(event, e=None, **detail):
        parts = [event] + ['%s=%s' % kv for kv in detail.items()]
        if e is not None:
            parts += [t for t in e.text().split(' ') if not ('reason' in detail and t.startswith('reason='))]
        return ' '.join(parts)

    def _owner_alive(self, pid):
        """The owner pid is still the process it was at launch: at the first call it must have started by our own
        start (an ancestor does; a reused pid doesn't), later its start time must be unchanged (pid reuse)."""
        if self._owner_start is None:
            starts = proc_starts([pid, self.pid])
            if starts is None:
                return pid_alive(pid)   # `ps` unusable: pid liveness; the next good read records the start
            s = starts.get(int(pid))
            me = starts.get(self.pid)
            if not started_by(s, me if me is not None else time.time()):
                return False
            self._owner_start = s
            return True
        s = proc_start(pid)
        if s is PS_UNKNOWN:
            return pid_alive(pid)
        return s is not None and abs(s - self._owner_start) <= START_SLACK

    # -- pidfile
    def _armed_other(self):
        rec = read_pidfile(self.pidfile)
        if not rec or rec[0] == self.pid or not self.is_wait(rec[0], rec[3]):
            return None
        pid, owner, sid = rec[0], rec[1], rec[2]
        same_owner = owner != '-' and self.owner is not None and owner == str(self.owner)
        same_sid = sid != '-' and self.sid is not None and sid == self.sid
        return pid if (same_owner or same_sid) else None

    def _still_ours(self):
        rec = read_pidfile(self.pidfile)
        return rec is not None and rec[0] == self.pid

    def release(self):
        if self.held and self._still_ours():
            try:
                os.unlink(self.pidfile)
            except OSError:
                pass
        self.held = False

    # -- check-in / refresh stamps
    def _spawn_head(self, spawn_id):
        """(head, epoch) the spawn's journal line recorded (`orch spawn` adds head=<sha>), else None."""
        from . import flow
        try:
            rec = flow.read_journal(self.task_dir)[int(spawn_id.rsplit('#', 1)[1])]
            t = _min_ts(rec.get('ts'))
            return (rec['head'], t) if isinstance(rec.get('head'), str) and rec['head'] and t is not None else None
        except (IndexError, ValueError, KeyError, AttributeError):
            return None

    def _harness(self, role, t_spawn, peers=(), agent_id=None):
        """harness_state for this task's spawn of `role`: the session is the wait's own, else status.md's
        `driver_session`."""
        sid = self.sid
        if not sid:
            try:
                from . import status as st
                v = st.Status.load(os.path.join(self.task_dir, 'status.md')).get(st.DRIVER_FIELD)
                sid = v.split()[0] if v else None
            except Exception:
                sid = None
        return harness_state(self.home or home_dir(), sid, role, t_spawn, self._hcache, peers, agent_id)

    def _checkin(self, now):
        path = os.path.join(self.state, 'checkin-%s.json' % self.key)
        stamps = _load_json(path)
        c = due_checkin(self.task_dir, now, stamps, self._harness, self._hcache.setdefault('parked', {}))
        if not c:
            return None
        role, silent, interval, spawn_id, n, final, hung, waiting, job = c
        prev = stamps.get(role) if isinstance(stamps.get(role), dict) else {}
        if prev.get('spawn') != spawn_id:
            prev = {}
        stamp = {'spawn': spawn_id, 'n': n, 'last': now, 'final': final in FINAL_STATES or bool(prev.get('final')),
                 'finished': final == 'finished' or bool(prev.get('finished', prev.get('final'))),
                 'hung': hung or bool(prev.get('hung'))}
        if job:
            stamp['job_ended'] = job[1]
        elif 'job_ended' in prev:
            stamp['job_ended'] = prev['job_ended']
        progress = streak = None
        if final or hung:       # a final row reports the row, a hung spawn the harness: the baseline stays as it was
            stamp.update((k, prev[k]) for k in ('head', 'out', 'log_n', 'none_streak') if k in prev)
            if hung:
                progress, streak = 'hung', prev.get('none_streak') if isinstance(prev.get('none_streak'), int) else 0
        else:
            progress, fields, streak = progress_since(self.task_dir, prev, self._spawn_head(spawn_id), role)
            if waiting:     # waiting on its own job counts as progress: the streak is left as it was
                progress, streak = 'waiting', prev.get('none_streak') if isinstance(prev.get('none_streak'), int) else 0
            stamp.update(fields, none_streak=streak)
        stamps[role] = stamp
        _write_atomic(path, json.dumps(stamps, sort_keys=True))
        return role, silent, interval, final, progress, streak, job and job[0]

    def _refresh(self, e, now):
        if not self.refresh or not self.sid:
            return False
        path = os.path.join(self.state, 'refresh-%s.json' % self.sid)
        logp = os.path.join(self.state, 'refresh-log.jsonl')
        s = _load_json(path)
        at = s.get('at') if isinstance(s.get('at'), (int, float)) else None
        if at is not None and s.get('verdict') is None and now - at >= REFRESH_VERDICT:
            fresh = (getattr(e, 't_sample', None) or 0) > at
            s.update(verdict='effective' if fresh else 'ineffective', verdict_at=now)
            _write_atomic(path, json.dumps(s, sort_keys=True))
            _append_jsonl(logp, {'ts': at, 'sid': self.sid, 'est': s.get('est'), 'line': s.get('line'),
                                 'fresh_sample_within_120s': fresh})
        if s.get('verdict') == 'ineffective' and now - (s.get('verdict_at') or 0) < REFRESH_OFF:
            return False
        if at is not None and now - at < REFRESH_EVERY:
            return False
        est, line, ext = getattr(e, 'est', None), getattr(e, 'line', None), getattr(e, 'ext', None)
        own = getattr(e, 'own_last', None)
        if est is None or line is None or est < line - STALE_NEAR or (e.age5 or 0) < 120 or (ext or 0) < 1 \
                or own is None or now - own >= REFRESH_WARM:
            return False
        _write_atomic(path, json.dumps({'at': now, 'est': round(est, 1), 'line': round(line, 1)}, sort_keys=True))
        _append_jsonl(logp, {'ts': now, 'sid': self.sid, 'est': round(est, 1), 'line': round(line, 1),
                             'fresh_sample_within_120s': None})
        return True

    # -- the loop
    def run(self):
        """-> (code, line). Removes its own pidfile on every exit path except superseded (not its file then)."""
        try:
            return self._run()
        finally:
            self.release()

    def _run(self):
        if self.owner is not None and not self.alive(self.owner):
            return 4, self.line('UNKNOWN', unknown('parent-dead'))
        other = self._armed_other()
        if other:
            return 0, 'ARMED pid=%d' % other
        _write_atomic(self.pidfile, '%d %s %s %d\n' % (self.pid, self.owner if self.owner is not None else '-',
                                                       self.sid or '-', int(self.clock())))
        self.held = True
        start = self.clock()
        e = self.est_fn()
        if e.state == 'UNKNOWN':
            return 4, self.line('UNKNOWN', e)
        paused = self.until_reset or task_state(self.task_dir) == 'paused_usage_limit'
        if not paused and e.state == 'STOP' and task_state(self.task_dir) != 'paused_user':
            return 2, self.line('STOP', e)
        # A task-less wait launched after the last known window's reset, before any sample of the new window: the
        # reset has passed and the estimate is below the line, which is the event its caller waits for. Watching for
        # STOP instead kept it silent until --max (a caller that saw STOP on the old window just before the reset).
        # A task wait is the orchestrator's STOP watcher (its 10 means "resume a paused task"): unchanged.
        if not paused and self.task_dir is None and getattr(e, 'rolled', False):
            return 10, self.line('RESET', e, reason='rolled')
        r5_0, p_0, t_pause = getattr(e, 'window', None), e.p5, start
        degraded = None
        first = True
        while True:
            now = self.clock()
            if self.owner is not None and not self.alive(self.owner):
                return 13, self.line('ENDED', e, reason='parent-dead')
            if not self._still_ours():
                self.held = False
                return 13, self.line('ENDED', e, reason='superseded')
            if now - start >= self.max_sec:
                return 13, self.line('ENDED', e, reason='max')
            ts = task_state(self.task_dir)
            if ts in ('done', 'abandoned', 'merged'):
                return 13, self.line('ENDED', e, reason='task-' + ts)
            if not first:
                e = self.est_fn()
            first = False
            if not paused and ts == 'paused_usage_limit':
                paused, t_pause = True, now
                if e.state != 'UNKNOWN':
                    r5_0, p_0 = getattr(e, 'window', None), e.p5
            held = ts == 'paused_user'     # the user paused the task: nothing to resume or watch (only paused_usage_limit resumes by itself)
            if held:
                pass
            elif paused:
                w = getattr(e, 'window', None)
                if r5_0 is not None and now >= r5_0 + 120:
                    return 10, self.line('RESET', e, reason='clock')
                if r5_0 is not None and w is not None and not getattr(e, 'rolled', False) and w > r5_0 + GROUP:
                    return 10, self.line('RESET', e, reason='new-window')
                if r5_0 is None and p_0 is not None and e.p5 is not None and e.p5 < p_0 - 5:
                    return 10, self.line('RESET', e, reason='hw-drop')
                if now - t_pause >= PAUSE_CAP:
                    return 10, self.line('RESET', e, reason='cap')
            elif e.state == 'STOP':
                return 2, self.line('STOP', e)
            bad = e.state == 'UNKNOWN' or (getattr(e, 'k_src', None) == 'none' and (e.age5 or 0) > DEGRADED_SEC)
            if bad and not (paused and r5_0 is not None):
                degraded = now if degraded is None else degraded
                if now - degraded >= DEGRADED_SEC:
                    return 4, self.line('UNKNOWN', e, reason='degraded')
            else:
                degraded = None
            if not paused and not held:
                if self.task_dir:
                    c = self._checkin(now)
                    if c:
                        extra = {'final': c[3]} if c[3] else {'progress': c[4], 'none_streak': c[5]}
                        if c[6]:
                            extra['agent'] = c[6]
                        return 11, self.line('CHECKIN', e, role=c[0], silent_min=c[1], interval=c[2], **extra)
                if self._refresh(e, now):
                    return 12, self.line('REFRESH', e)
            self.sleep(self.interval)


# -- CLI -----------------------------------------------------------------------------------------

def _bound(v, name):
    x = float(v)
    if not 1 <= x <= 100:
        raise ValueError('%s must be 1-100' % name)
    return x


def _signal_exit(signum, frame):
    raise SystemExit(128 + signum)   # unwinds through Wait.run's finally: the pidfile goes


def cmd_wait(ns):
    """Exit code only from the wait table (0/2/4/10/11/12/13); every error in here -> 4. Signals -> 128+N."""
    import signal
    w = None
    try:
        line = _bound(ns.line, '--line') if ns.line is not None else None
        interval = float(ns.interval)
        max_sec = float(ns.max)
        if not (interval > 0 and max_sec > 0):
            raise ValueError('--interval and --max must be > 0')
        owner = ns.parent_pid if ns.parent_pid is not None else os.environ.get('CLAUDE_PID')
        owner = int(owner) if owner not in (None, '') else None
        sid = ns.session or os.environ.get('CLAUDE_CODE_SESSION_ID') or None
        task = getattr(ns, 'task_sub', None) or getattr(ns, 'task', None)
        task_dir, key = None, wait_key(sid=sid)
        if task:
            from . import cli
            from .paths import task_names
            try:
                task_dir = cli.get_task(ns)
            except Exception:
                print(Wait.line('UNKNOWN', unknown('task-unresolved')))
                return 4
            key = wait_key(*task_names(task_dir))
        home = home_dir()
        state = state_dir(home)
        sc = Scanner()
        w = Wait(state, key, lambda: safe_estimate(home=home, state=state, line=line, session=sid, scanner=sc),
                 task_dir=task_dir, owner=owner, sid=sid, interval=interval, max_sec=max_sec,
                 until_reset=ns.until_reset, refresh=ns.refresh, home=home)
        for name in ('SIGTERM', 'SIGINT', 'SIGHUP'):   # Windows has no SIGHUP
            if hasattr(signal, name):
                signal.signal(getattr(signal, name), _signal_exit)
        code, text = w.run()
    except Exception as exc:
        if w is not None:
            w.release()
        code, text = 4, Wait.line('UNKNOWN', unknown(type(exc).__name__))
    print(text)
    sys.stdout.flush()
    return code


def cmd_usage(ns, extra):
    """Exit code only from OK/WARN/STOP/STALE/UNKNOWN; every error -> UNKNOWN (4)."""
    if ns.mode == 'wait':
        return cmd_wait(ns)
    try:
        line = _bound(ns.line, '--line') if ns.line is not None else None
        warn = _bound(ns.warn, '--warn') if ns.warn is not None else None
        e = safe_estimate(line=line, warn=warn, session=ns.session)
    except Exception as exc:
        e = unknown(type(exc).__name__)
    wait = None
    task = getattr(ns, 'task_sub', None) or getattr(ns, 'task', None)
    if task:
        wait = 'none'
        try:
            from . import cli
            from .paths import task_names
            repo, slug = task_names(cli.get_task(ns))
            if wait_armed(state_dir(), wait_key(repo, slug)):
                wait = 'armed'
        except Exception:
            pass
    if ns.json:
        print(json.dumps(e.as_dict(wait), sort_keys=False))
    else:
        print(e.text(wait))
    return e.code


def register(add):
    sp = add('usage', cmd_usage, '5h usage estimate and dynamic stop line (exit 0 OK 1 WARN 2 STOP 3 STALE 4 UNKNOWN);'
             ' `usage wait`: silent until an event (0 ARMED 2 STOP 4 UNKNOWN 10 RESET 11 CHECKIN 12 REFRESH 13 ENDED)')
    sp.add_argument('mode', nargs='?', default='check', choices=['check', 'wait'])
    sp.add_argument('--interval', default='30', help='wait: seconds between polls')
    sp.add_argument('--max', default='21600', help='wait: give up (ENDED) after this many seconds')
    sp.add_argument('--until-reset', action='store_true', help='wait: paused mode, exit only on RESET')
    sp.add_argument('--refresh', action='store_true', help='wait: allow the REFRESH wake (off by default)')
    sp.add_argument('--parent-pid', default=None, help='wait: end when this pid dies (default $CLAUDE_PID)')
    sp.add_argument('--json', action='store_true')
    sp.add_argument('--line', default=None, help='fixed STOP threshold 1-100 (not clamped)')
    sp.add_argument('--warn', default=None, help='fixed WARN threshold 1-100')
    sp.add_argument('--session', default=None, help='this session id (default $CLAUDE_CODE_SESSION_ID)')
