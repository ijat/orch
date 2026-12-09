import { expect } from 'claude-code/testing'
import { test } from './fixtures/budget'

import { parseGate, parsePoll } from '../hooks/pa/lib'
import {
  ADD_REFUSED, BUSY_BELOW, CHECK_LIST_ARGV, DRIVER_PREFIXES, GATE_ARGV, LIST_ARGV, NEEDS_CHECK, NOTERM_TEXT, OFF_TEXT, adoptArgv, addPath, busyBelow, cardModel, checkAskArgv, closeArgv, closedReasonWords,
  cardKind, checkLines, foldedWords, headerWords, repoTitle,
  driverBanner, driverProblem, focusArgv, needsCheck, nextValue, normPath, openArgv, overrideArgv, parseChecks, parseList, parseSetting, pollArgv, refusalLine, releaseArgv,
  repoOf, sameRepo,
} from '../hooks/pane/agents'
import type { ModelInput, PaSettings } from '../hooks/pane/agents'
import { nextFresh, parseFresh } from '../hooks/pane/lib'
import type { StatusTask } from '../types'

// The pure half of the Project agents card (M5 step 2): parsers, scope and tree, row words, header, alerts, checks,
// refusal classifiers, setting steps, argv builders. orch-pane.test.tsx runs the reads through the engine.

const ME = '11111111-1111-4111-8111-111111111111'
const OTHER = '22222222-2222-4222-8222-222222222222'
const uid = (n: number) => `00000000-0000-4000-8000-${String(n).padStart(12, '0')}`
const aid = (n: number) => `pa-${String(n).padStart(12, '0')}`
const NOW = Date.parse('2026-11-29T10:00:00Z')
const ago = (min: number) => new Date(NOW - min * 60000).toISOString().replace(/\.\d+Z$/, 'Z')
const REPO = '/work/luneterm'

type Raw = Record<string, unknown>
function agent(n: number, fields: Raw = {}, derived: Raw = {}): Raw {
  return {
    v: 1, id: aid(n), repo_root: `/work/repo${n}`, task: 'general', session_id: uid(1000 + n), name: `repo${n}: general`, origin: 'opened', cwd: `/work/repo${n}`,
    worktree: null, root: { session_id: ME, repo_root: REPO }, terminal: { kind: 'luneterm', instance: 'i', tab_id: n + 1, group: 'g', by_orch: true },
    owners: [{ session_id: ME, repo_root: REPO, agent_id: null, since: ago(60) }], state: 'idle', state_at: ago(12), question: null, user_input_at: null,
    served_at: null, compacted_at: null, closed_reason: null, close_blocked: null,
    derived: { shown: fields.state ?? 'idle', twin: false, live: true, close_blocked: fields.close_blocked ?? null, ...derived },
    ...fields,
  }
}
const blocked = (why: string) => ({ why, at: ago(1) })
const listOf = (agents: Raw[], extra: Raw = {}) => JSON.stringify({ v: 1, sessions: 'ok', agents, unmanaged: [], unreadable: [], ...extra })
const read = (agents: Raw[], extra: Raw = {}) => parseList(listOf(agents, extra))!

const SETTINGS: PaSettings = { mode: 'auto', max: 6, idleMin: 30 }
const NO_MAX: PaSettings = { mode: null, max: null, idleMin: null }
function model(agents: Raw[], extra: Partial<ModelInput> = {}, listExtra: Raw = {}) {
  return cardModel({
    list: read(agents, listExtra), poll: null, checks: null, tasks: [], me: ME, myRepo: REPO, windows: false, settings: SETTINGS, now: NOW, ...extra,
  })
}
const rowsOf = (m: ReturnType<typeof model>) => m.groups.flatMap(g => g.rows)

// -- parsers --------------------------------------------------------------------------------------------

test('list: a good answer, a bad shape and a forged id', () => {
  const list = read([agent(1), agent(2, { id: '--all' }), agent(3, { session_id: 'nope' }), agent(4, { state: 'weird' }), { id: aid(5) }])
  expect(list.agents.map(a => a.id)).toEqual([aid(1)])
  expect(list.agents[0]).toMatchObject({ task: 'general', origin: 'opened', byOrch: true, shown: 'idle', twin: false, live: true, closeBlocked: null, background: false })
  for (const bad of ['', 'x', '[]', '{}', '{"v":2,"agents":[]}', '{"v":1}', '{"v":1,"agents":{}}']) expect(parseList(bad)).toBeNull()
  // an owner that has no shape drops its whole record; a forged owner agent id too
  expect(read([agent(1, { owners: [{ session_id: 'x', agent_id: null }] }), agent(2, { owners: [{ session_id: ME, agent_id: '--force' }] })]).agents).toEqual([])
  expect(read([agent(1, { owners: [] })]).agents).toHaveLength(1)
})

test('list: unmanaged and unreadable', () => {
  const list = read([], {
    unmanaged: [{ session_id: OTHER, name: 'n', cwd: '/c' }, { session_id: uid(9), name: 'm', cwd: '/d', adoptable: false }, { name: 'no id' }, 5],
    unreadable: ['a.json', 'b.json'],
  })
  expect(list.unmanaged).toEqual([{ sessionId: OTHER, name: 'n', cwd: '/c', adoptable: true }, { sessionId: uid(9), name: 'm', cwd: '/d', adoptable: false }])
  expect(list.unreadable).toBe(2)
  expect(read([], { unmanaged: null }).unmanaged).toBeNull()
  expect(read([], { unreadable: 3 }).unreadable).toBe(3)
})

function check(id: string, fields: Raw = {}): Raw {
  return {
    v: 1, id, by: ME, repo: REPO, action: 'stop', target: { agent: aid(1) }, asked: [], affected: [], unknown: [], blockers: [], state: 'open',
    created: ago(1), decided_at: null, overridden_at: null, overridden_by: null, ...fields,
  }
}
const ck = (n: number) => `ck-${String(n).padStart(12, '0')}`
const checksOf = (checks: Raw[]) => JSON.stringify({ v: 1, checks, unreadable: [] })

test('check list: a good answer, a bad shape and a forged id', () => {
  const got = parseChecks(checksOf([check(ck(1)), check('--all'), check(ck(2), { state: 'maybe' }), check(ck(3), { by: 'x' }), check(ck(4), { target: { a: 'x', b: 'y' } }),
    check(ck(5), { asked: [{ session_id: OTHER, reply: 'sure' }] }), 7]))!
  expect(got.map(c => c.id)).toEqual([ck(1)])
  expect(got[0]).toMatchObject({ by: ME, action: 'stop', target: aid(1), state: 'open', decidedAt: null, overriddenAt: null })
  for (const bad of ['', '[]', '{}', '{"v":1}', '{"v":2,"checks":[]}']) expect(parseChecks(bad)).toBeNull()
})

test('the extended gate and poll parsers keep their old fields and add the new', () => {
  expect(parseGate('{"v":1,"value":"off","setting":"auto","why":"no-terminal","detail":"LUNETERM_BIN is not set"}'))
    .toEqual({ on: false, value: 'off', why: 'no-terminal', detail: 'LUNETERM_BIN is not set', setting: 'auto' })
  expect(parseGate('{"v":1,"value":"off","setting":"weird","detail":3}')).toMatchObject({ detail: null, setting: null })
  const poll = parsePoll(JSON.stringify({ inbox: [], notices: [{ seq: 1, name: 'a', text: 't', kind: 'question', at: '2026-11-29T09:58:00Z' }, { seq: 2, text: 'u', kind: 4, at: 5 }], held: [] }))!
  expect(poll.notices).toEqual([
    { seq: 1, name: 'a', text: 't', kind: 'question', at: '2026-11-29T09:58:00Z' },
    { seq: 2, name: '', text: 'u', kind: '', at: null },
  ])
})

// -- repo identity -----------------------------------------------------------------------------------------

test('the repo of a git common dir, and path forms on Windows', () => {
  expect(repoOf('/work/luneterm/.git\n', false)).toBe('/work/luneterm')
  expect(repoOf('/work/luneterm/.git/\n', false)).toBe('/work/luneterm')
  expect(repoOf('C:\\R\\.git\r\n', true)).toBe('C:/R')
  expect(repoOf('C:/R/.git\n', true)).toBe('C:/R')
  for (const bad of ['', '\n', 'fatal: not a repo', 'relative/.git', '/bare.git', '/.git']) expect(repoOf(bad, false)).toBeNull()
  expect(repoOf('C:/R/.git', false)).toBeNull() // a drive path is no path off Windows
  expect(normPath('C:\\R\\', true)).toBe('c:/r')
  expect(sameRepo('C:\\R', 'c:/r', true)).toBe(true)
  expect(sameRepo('C:\\R', 'c:/r', false)).toBe(false)
  expect(sameRepo('/a', null, false)).toBe(false)
  expect(sameRepo('/a/b/', '/a/b', false)).toBe(true)
})

// -- scope and tree (D1) --------------------------------------------------------------------------------------

const idsOf = (m: ReturnType<typeof model>) => {
  const out: string[] = []
  const walk = (rows: ReturnType<typeof rowsOf>) => rows.forEach(r => { out.push(r.id); walk(r.children) })
  walk(rowsOf(m))
  return out
}

test('scope: this session as root, this repo as root, an owner entry; nothing else', () => {
  const mine = agent(1) // root session = me
  const theirs = [{ session_id: OTHER, repo_root: REPO, agent_id: null, since: ago(5) }]
  const sameRepoRoot = agent(2, { root: { session_id: OTHER, repo_root: REPO }, owners: theirs }) // a new session in X
  const owned = agent(3, { root: { session_id: OTHER, repo_root: '/else' }, owners: [{ session_id: ME, repo_root: REPO, agent_id: null, since: ago(5) }] })
  const foreign = agent(4, { root: { session_id: OTHER, repo_root: '/else' }, owners: [{ session_id: OTHER, repo_root: '/else', agent_id: null, since: ago(5) }] })
  const adopted = agent(5, { origin: 'adopted', root: null, owners: [{ session_id: ME, repo_root: REPO, agent_id: null, since: ago(5) }] })
  const closedMine = agent(6, { state: 'closed', closed_reason: 'self', state_at: ago(60) }) // M's closed session, seen again
  expect(idsOf(model([mine, sameRepoRoot, owned, foreign, adopted, closedMine]))).toEqual([aid(1), aid(2), aid(3), aid(5)])
  const m = model([mine, sameRepoRoot, owned, foreign, adopted, closedMine])
  expect(m.closed.rows.map(r => r.id)).toEqual([aid(6)])
  // the repo is unknown: only the session rules apply
  expect(idsOf(model([mine, sameRepoRoot], { myRepo: null }))).toEqual([aid(1)])
  // a Windows repo compares after normalising
  const win = agent(7, { root: { session_id: OTHER, repo_root: 'C:\\R' }, owners: theirs })
  expect(idsOf(model([win], { myRepo: 'c:/r', windows: true }))).toEqual([aid(7)])
  expect(idsOf(model([win], { myRepo: 'c:/r', windows: false }))).toEqual([])
})

test('tree: children nest under their owner agent, in any repo, as `repo · task`', () => {
  const parent = agent(1, { repo_root: '/work/luneui-rs', task: 'tab-labels', state: 'working' })
  const child = agent(2, { repo_root: '/work/lunepack-rs', task: 'publish-fix', state: 'question', owners: [{ session_id: ME, repo_root: REPO, agent_id: aid(1), since: ago(3) }] })
  const sibling = agent(3, { repo_root: '/work/luneui-rs', task: 'dark-glass' })
  const m = model([child, parent, sibling])
  expect(m.groups.map(g => g.title)).toEqual(['luneui-rs'])
  const rows = m.groups[0]!.rows
  expect(rows.map(r => r.label)).toEqual(['dark-glass', 'tab-labels'])
  expect(rows[1]!.children.map(r => r.label)).toEqual(['lunepack-rs · publish-fix'])
  const same = model([parent, agent(4, { repo_root: '/work/luneui-rs', task: 'inner', owners: [{ session_id: ME, repo_root: REPO, agent_id: aid(1), since: ago(3) }] })])
  expect(same.groups[0]!.rows[0]!.children.map(r => r.label)).toEqual(['inner'])
})

test('tree: a hand-made owner cycle shows each record once and ends', () => {
  const a = agent(1, { task: 'a', owners: [{ session_id: ME, repo_root: REPO, agent_id: aid(2), since: ago(1) }] })
  const b = agent(2, { task: 'b', owners: [{ session_id: ME, repo_root: REPO, agent_id: aid(1), since: ago(1) }] })
  const ids = idsOf(model([a, b]))
  expect([...ids].sort()).toEqual([aid(1), aid(2)])
  expect(ids).toHaveLength(2)
  // a record with a closed owner has no shown owner: top-level
  const closed = agent(3, { state: 'closed', closed_reason: 'user' })
  const orphan = agent(4, { owners: [{ session_id: ME, repo_root: REPO, agent_id: aid(3), since: ago(1) }] })
  expect(rowsOf(model([closed, orphan])).map(r => r.id)).toEqual([aid(4)])
})

test('groups are by repo, alphabetical; a project agent lists the running roles of the tasks it drives', () => {
  const task = (driver: string | null, roles: number): StatusTask => ({ driver, running: { roles: Array.from({ length: roles }, () => ({ role: 'implementer', state: 'in_progress', step: null, note: '' })), last_spawn: null } }) as unknown as StatusTask
  const m = model([agent(1, { repo_root: '/w/zeta', task: 'z' }), agent(2, { repo_root: '/w/alpha', task: 'a' })], { tasks: [task(uid(1002), 1), task(uid(1002), 0), task(uid(1001), 1), task(null, 1)] })
  expect(m.groups.map(g => g.title)).toEqual(['alpha', 'zeta'])
  expect(m.groups[0]!.rows[0]!.taskAgents).toHaveLength(1)
  expect(m.groups[1]!.rows[0]!.taskAgents).toHaveLength(1)
})

// -- row words ------------------------------------------------------------------------------------------------

test('row words: state and age on the right', () => {
  const m = model([
    agent(1, { task: 'w', state: 'working', state_at: ago(4) }),
    agent(2, { task: 'i', state: 'idle', state_at: ago(12) }),
    agent(3, { task: 'q', state: 'question', state_at: ago(2), question: { kind: 'ask', text: 'Push 2 commits?\x1b[31m', at: ago(2) } }),
    agent(4, { task: 's', state: 'starting', state_at: ago(1) }, { shown: 'stalled' }),
    agent(5, { task: 't', state: 'starting', state_at: ago(1) }),
    agent(6, { task: 'u', state: 'adopting', state_at: ago(1), origin: 'adopted', root: null }),
  ])
  const by = Object.fromEntries(rowsOf(m).map(r => [r.task, r]))
  expect(by.w!.right).toBe('working 4m')
  expect(by.i!.right).toBe('idle 12m')
  expect(by.q!.right).toBe('question 2m')
  expect(by.q!.questionText).toBe('Push 2 commits?[31m')
  expect(by.s!.right).toBe('stalled')
  expect(by.t!.right).toBe('starting')
  expect(by.u!.right).toBe('adopting')
  expect(by.w!.questionText).toBeNull()
})

test('row words: blocked, twin and not-running warnings', () => {
  const m = model([
    agent(1, { task: 'a', close_blocked: blocked('last-tab') }),
    agent(2, { task: 'b', close_blocked: blocked('tab-mismatch') }),
    agent(3, { task: 'c', close_blocked: blocked('tab-missing') }),
    agent(4, { task: 'd' }, { twin: true }),
    agent(5, { task: 'e' }, { live: false }),
    agent(6, { task: 'f' }, { live: null }),
    agent(7, { task: 'g', close_blocked: blocked('odd\x1b[0m') }),
    agent(8, { task: 'h', state: 'closed', closed_reason: 'user' }, { live: false }),
  ])
  const w = Object.fromEntries(rowsOf(m).map(r => [r.task, r.warnings]))
  expect(w.a).toEqual(['last tab: close it by hand'])
  expect(w.b).toEqual(['tab mismatch'])
  expect(w.c).toEqual(['tab missing'])
  expect(w.d).toEqual(['runs twice'])
  expect(w.e).toEqual(['not running'])
  expect(w.f).toEqual([])
  expect(w.g).toEqual(['odd[0m'])
  expect(w.h).toBeUndefined() // closed rows are in Closed
})

test('row words: the opener line', () => {
  const owner = (agent_id: string | null, session = ME) => ({ session_id: session, repo_root: REPO, agent_id, since: ago(1) })
  const m = model([
    agent(1, { task: 'p' }),
    agent(2, { task: 'c', owners: [owner(aid(1))] }),
    agent(3, { task: 'x', owners: [owner(null, OTHER)], root: { session_id: OTHER, repo_root: REPO } }),
    agent(4, { task: 'y', owners: [owner(null), owner(null, OTHER)] }),
    agent(5, { task: 'z', origin: 'adopted', root: null, owners: [owner(null)], served_at: ago(3) }),
    agent(6, { task: 'n', owners: [owner(aid(99))] }),
  ])
  const flat: Record<string, string> = {}
  const walk = (rows: ReturnType<typeof rowsOf>) => rows.forEach(r => { flat[r.task] = r.opener; walk(r.children) })
  walk(rowsOf(m))
  expect(flat.p).toBe('opened by this session')
  expect(flat.c).toBe('opened by p')
  expect(flat.x).toBe('opened by another session')
  expect(flat.y).toBe('opened by this session · +1')
  expect(flat.z).toBe('yours, adopted')
  expect(flat.n).toBe('opened by another session')
})

test('row words: closes in, waiting on, and an adopted agent that has served nothing', () => {
  // idle 12 minutes of 30: closes in 18m
  const idle = agent(1, { task: 'idle', state_at: ago(12) })
  expect(rowsOf(model([idle]))[0]!.closes).toBe('closes in 18m')
  expect(rowsOf(model([idle]))[0]!.second).toBe('opened by this session · closes in 18m')
  expect(rowsOf(model([agent(1, { state_at: ago(40) })]))[0]!.closes).toBe('closes soon')
  expect(rowsOf(model([idle], { settings: { ...SETTINGS, idleMin: null } }))[0]!.closes).toBeNull()
  // working: no closing time
  expect(rowsOf(model([agent(1, { state: 'working' })]))[0]!.closes).toBeNull()
  // an adopted agent closes only once it has served
  const adopted = (served: string | null) => agent(1, { task: 'ad', origin: 'adopted', root: null, served_at: served, owners: [{ session_id: ME, repo_root: REPO, agent_id: null, since: ago(1) }] })
  expect(rowsOf(model([adopted(null)]))[0]!.closes).toBeNull()
  expect(rowsOf(model([adopted(ago(5))]))[0]!.closes).toBe('closes in 18m')
  expect(rowsOf(model([adopted(ago(5))]))[0]!.second).toBe('yours, adopted · closes in 18m')
  // a busy child: waiting on it, and no closing time
  const parent = agent(1, { task: 'parent' })
  const child = agent(2, { task: 'child', state: 'working', owners: [{ session_id: ME, repo_root: REPO, agent_id: aid(1), since: ago(1) }] })
  const m = model([parent, child])
  expect(rowsOf(m)[0]!.waiting).toBe('waiting on child')
  expect(rowsOf(m)[0]!.closes).toBeNull()
  // a busy grandchild in another repo counts too
  const grand = agent(3, { task: 'grand', repo_root: '/other', state: 'question', owners: [{ session_id: ME, repo_root: REPO, agent_id: aid(2), since: ago(1) }] })
  const idleChild = agent(2, { task: 'child', state: 'idle', owners: [{ session_id: ME, repo_root: REPO, agent_id: aid(1), since: ago(1) }] })
  expect(rowsOf(model([parent, idleChild, grand]))[0]!.waiting).toBe('waiting on child')
  // a stalled child is not busy (as pa_store.busy)
  expect(rowsOf(model([parent, agent(2, { task: 'child', state: 'starting', owners: [{ session_id: ME, repo_root: REPO, agent_id: aid(1), since: ago(1) }] }, { shown: 'stalled' })]))[0]!.waiting).toBeNull()
})

test('D21: an idle child held by its own background work keeps its parent from closing; anything but true does not', () => {
  const parent = agent(1, { task: 'parent' })
  const owners = [{ session_id: ME, repo_root: REPO, agent_id: aid(1), since: ago(1) }]
  const child = (extra: Raw) => agent(2, { task: 'child', state: 'idle', owners, ...extra })
  const parentRow = (kids: Raw[]) => rowsOf(model([parent, ...kids]))[0]!
  // the same child with no flag: the parent closes as at the test above
  expect(parentRow([child({})]).closes).toBe('closes in 18m')
  expect(parentRow([child({})]).waiting).toBeNull()
  const held = parentRow([child({ background: true })])
  expect(held.closes).toBeNull()
  expect(held.waiting).toBe('waiting on child')
  expect(held.second).toBe('opened by this session · waiting on child')
  for (const value of [false, 'true', 1, 'yes', null]) {
    const row = parentRow([child({ background: value })])
    expect([value, row.closes, row.waiting]).toEqual([value, 'closes in 18m', null])
  }
  // only an idle child is held: a closed one with a stale flag, nothing
  expect(parentRow([child({ state: 'closed', background: true })]).closes).toBe('closes in 18m')
  // held at depth 2 counts too
  const grand = agent(3, { task: 'grand', state: 'idle', background: true, owners: [{ session_id: ME, repo_root: REPO, agent_id: aid(2), since: ago(1) }] })
  expect(parentRow([child({}), grand]).waiting).toBe('waiting on child')
  expect(parentRow([child({}), grand]).closes).toBeNull()
})

test('closed reasons, in words', () => {
  expect(closedReasonWords('self')).toBe('closed after being idle')
  expect(closedReasonWords('user')).toBe('closed by you')
  expect(closedReasonWords('force')).toBe('stopped')
  expect(closedReasonWords('tab-gone')).toBe('its tab was closed')
  expect(closedReasonWords('open-failed: no luneterm')).toBe('did not open: no luneterm; a tab may still be open')
  expect(closedReasonWords('odd\x1b[2J reason')).toBe('odd[2J reason')
  expect(closedReasonWords('x'.repeat(100))).toBe('x'.repeat(60))
  expect(closedReasonWords(null)).toBeNull()
  const m = model([
    agent(1, { task: 'a', state: 'closed', closed_reason: 'self', state_at: ago(60) }),
    agent(2, { task: 'b', state: 'closed', closed_reason: 'user', state_at: ago(5) }),
    agent(3, { task: 'c', state: 'closed', closed_reason: 'force', state_at: ago(20) }),
    agent(4, { task: 'd', state: 'closed', closed_reason: 'tab-gone', state_at: ago(200) }),
  ])
  expect(m.closed.rows.map(r => r.task)).toEqual(['b', 'c', 'a'])
  expect(m.closed.more).toBe(1)
  expect(m.closed.rows[0]).toMatchObject({ label: 'repo2 · b', closedAgo: 'closed 5m ago', reason: 'closed by you' })
})

// -- header ----------------------------------------------------------------------------------------------------

test('header: questions of the shown agents, k of max open machine-wide (an adopted agent is not counted)', () => {
  const adopted = agent(3, { origin: 'adopted', root: null, state: 'question', terminal: { kind: 'luneterm', instance: null, tab_id: null, group: null, by_orch: false },
    owners: [{ session_id: ME, repo_root: REPO, agent_id: null, since: ago(1) }] })
  const foreignOpen = agent(4, { root: { session_id: OTHER, repo_root: '/else' }, owners: [{ session_id: OTHER, repo_root: '/else', agent_id: null, since: ago(1) }] })
  const closed = agent(5, { state: 'closed', closed_reason: 'user' })
  const m = model([agent(1, { state: 'question', question: { kind: 'ask', text: 'q', at: ago(1) } }), agent(2, { state: 'working' }), adopted, foreignOpen, closed])
  expect(m.header).toEqual({ questions: 2, working: 1, open: 3, max: 6 })
  expect(model([], { settings: NO_MAX }).header.max).toBeNull()
})

// -- unmanaged -----------------------------------------------------------------------------------------------

test('unmanaged: this session left out; adopt only when adoptable, a UUID and outside this repo', () => {
  const m = model([], {}, {
    unmanaged: [
      { session_id: ME, name: 'me', cwd: '/x' },
      { session_id: OTHER, name: 'lunecrypto', cwd: '/work/lunecrypto' },
      { session_id: uid(7), name: 'chain', cwd: '/work/c', adoptable: false },
      { session_id: uid(8), name: 'here', cwd: `${REPO}/sub` },
      { session_id: uid(9), name: 'also here', cwd: `${REPO}/` },
      { session_id: 'not-a-uuid', name: 'odd', cwd: '/work/odd' },
      { session_id: uid(10), name: 'near', cwd: `${REPO}-two` },
    ],
  })
  expect(m.unmanaged.rows.map(r => [r.name, r.canAdopt, r.reason])).toEqual([
    ['lunecrypto', true, null],
    ['chain', false, "part of an agent's chain"],
    ['here', false, 'in this repo'],
    ['also here', false, 'in this repo'],
    ['odd', false, null],
    ['near', true, null],
  ])
  expect(m.unmanaged.note).toBeNull()
  expect(model([], {}, { unmanaged: null }).unmanaged.note).toBe("Claude Code's session files cannot be read")
  expect(model([], {}, { unreadable: ['a.json', 'b.json'] }).unmanaged.unreadable).toBe('2 agent records cannot be read')
  expect(model([]).unmanaged.unreadable).toBeNull()
})

// -- alerts ------------------------------------------------------------------------------------------------------

const pollOf = (notices: Raw[], held: Raw[] = []) => parsePoll(JSON.stringify({ inbox: [], notices, held }))!

test('alerts: newest first, the last 24 hours only, three shown and a count, control characters stripped', () => {
  const notice = (seq: number, kind: string, name: string, text: string, min: number): Raw => ({ seq, kind, name, text, at: ago(min) })
  const poll = pollOf([
    notice(1, 'question', 'lunepack-rs', 'ask: which branch?', 2),
    notice(2, 'closed-idle', 'lune-rs', 'lune-rs closed itself while idle', 60),
    notice(3, 'limit', '', 'message limit \x1b[31mreached\u202e', 10),
    notice(4, 'check', 'x', 'old', 25 * 60),
    notice(5, 'twin', '', 'two live processes', 90),
    { seq: 6, kind: 'twin', name: '', text: 'no time' },
  ])
  const m = model([], { poll })
  expect(m.alerts.shown).toEqual([
    { kind: 'question', icon: '?', text: 'lunepack-rs asked a question', age: '2m' },
    { kind: 'limit', icon: '!', text: 'message limit [31mreached', age: '10m' },
    { kind: 'closed-idle', icon: '✓', text: 'lune-rs closed after being idle', age: '1h 0m' },
  ])
  expect(m.alerts.more).toBe(1)
  // a held message comes first
  const held = model([], { poll: pollOf([notice(1, 'question', 'a', 'q', 1)], [{ seq: 4, reason: 'class', from: { name: 'lunestats\x1b[0m' } }]) })
  expect(held.alerts.shown[0]).toEqual({ kind: 'held', icon: '!', text: "lunestats[0m's message waits: the two sessions run in different permission modes", age: null })
  expect(model([]).alerts).toEqual({ shown: [], more: 0 })
})

// -- checks ---------------------------------------------------------------------------------------------------------

test('checks: those by this session or by a session of a shown agent; open ones and settled ones for ten minutes', () => {
  const mineAgent = agent(1, { task: 'tab-labels' })
  const checks = parseChecks(checksOf([
    check(ck(1), { by: ME, state: 'open', created: ago(1), asked: [{ session_id: OTHER, at: ago(1), reply: null, reply_at: null }],
      affected: [{ kind: 'session', id: OTHER, name: 'lunestats\x1b[0m', why: 'edits files', ask: OTHER }], action: 'merge', target: { branch: 'main' }, repo: '/work/luneterm' }),
    check(ck(2), { by: uid(1001), state: 'clash', created: ago(30), decided_at: ago(5), asked: [{ session_id: OTHER, at: ago(30), reply: 'wait', reply_at: ago(5) }],
      blockers: [{ kind: 'session', id: OTHER, name: 'busy one', why: 'said wait', ask: null }] }),
    check(ck(3), { by: ME, state: 'clear', created: ago(40), decided_at: ago(30) }), // settled long ago: not shown
    check(ck(4), { by: OTHER, state: 'open' }), // somebody else's
    check(ck(5), { by: ME, state: 'clash', created: ago(30), decided_at: ago(20), overridden_at: ago(2), overridden_by: ME }),
    check(ck(6), { by: ME, state: 'clear', created: ago(9), decided_at: ago(8) }),
    check(ck(7), { by: ME, state: 'open', unknown: [{ kind: 'session', id: 'abc', why: 'mode unknown' }], created: ago(2) }),
  ]))!
  const m = model([mineAgent], { checks })
  expect(m.checks.map(c => [c.id, c.state, c.own])).toEqual([[ck(1), 'open', true], [ck(2), 'clash', false], [ck(5), 'overridden', true], [ck(6), 'clear', true], [ck(7), 'open', true]])
  expect(m.checks[0]).toMatchObject({
    headline: 'Waiting: merge main in luneterm', status: 'waiting', age: '1m', asked: [{ name: 'lunestats[0m', reply: 'no answer' }], affected: [{ name: 'lunestats[0m', why: 'edits files' }],
  })
  expect(m.checks[1]).toMatchObject({ headline: 'Clash: stop tab-labels', asked: [{ name: OTHER.slice(0, 8), reply: 'wait' }], blockers: [{ name: 'busy one', why: 'said wait' }] })
  expect(m.checks[2]).toMatchObject({ status: 'overridden · 2m' })
  expect(m.checks[4]).toMatchObject({ unknown: [{ name: 'abc', why: 'mode unknown' }] })
  // the card shows no check of any session when it shows no agent and the check is not this session's
  expect(model([], { checks: checks.filter(c => c.by !== ME) }).checks).toEqual([])
})

test('checks: the check of the pane\'s own pending action stays past ten minutes; the others are still cut', () => {
  const checks = parseChecks(checksOf([
    check(ck(1), { by: ME, state: 'clash', created: ago(40), decided_at: ago(30) }),
    check(ck(2), { by: ME, state: 'clash', created: ago(40), decided_at: ago(30) }),
  ]))!
  expect(model([], { checks }).checks).toEqual([])
  expect(model([], { checks, pinnedCheck: ck(2) }).checks.map(c => c.id)).toEqual([ck(2)])
})

// -- suggestions -------------------------------------------------------------------------------------------------

test('suggestions: repos the registry knows and the card does not show, newest first, at most five', () => {
  const shown = agent(1, { repo_root: '/work/shown' })
  const foreign = (n: number, repo: string, min: number) =>
    agent(n, { repo_root: repo, root: { session_id: OTHER, repo_root: '/else' }, owners: [{ session_id: OTHER, repo_root: '/else', agent_id: null, since: ago(1) }], state_at: ago(min) })
  const many = Array.from({ length: 7 }, (_, i) => foreign(10 + i, `/work/r${i}`, 100 + i))
  const m = model([shown, foreign(30, '/work/shown', 1), foreign(31, REPO, 1), foreign(32, '/work/r0', 1), ...many])
  expect(m.suggestions.map(s => s.name)).toEqual(['r0', 'r1', 'r2', 'r3', 'r4'])
  expect(m.suggestions[0]!.path).toBe('/work/r0')
  expect(model([]).suggestions).toEqual([])
})

// -- classifiers (D5) -------------------------------------------------------------------------------------------------

test('refusal classifiers match the CLI wording after `orch: `, and not a near miss', () => {
  const real = `orch: ${NEEDS_CHECK}: run \`orch project-agents check ask /r --for stop --agent pa-0123456789ab --json\`, then pass --check <id>\n`
  expect(needsCheck(real)).toBe(true)
  expect(needsCheck(real.replace('orch: ', ''))).toBe(true)
  expect(needsCheck('orch: note: this needs a clear clash check')).toBe(false)
  expect(needsCheck('orch: check ck-000000000000 is for forget, not stop')).toBe(false)
  expect(refusalLine(real)).toMatch(/^this needs a clear clash check: run `orch project-agents check ask/)
  expect(refusalLine('\n  orch: a\x1b[31mb  \nsecond')).toBe('a[31mb')
  expect(busyBelow(`orch: pa-0123456789ab ${BUSY_BELOW}: pa-aaaaaaaaaaaa`)).toBe(true)
  expect(busyBelow(`orch: pa-0123456789 ${BUSY_BELOW}`)).toBe(false)
  expect(busyBelow(`orch: x pa-0123456789ab ${BUSY_BELOW}`)).toBe(false)
  expect(busyBelow('orch: pa-0123456789ab is already closed')).toBe(false)
  for (const line of ['no usable terminal: x', "Luneterm's tab control is off", 'Luneterm speaks control protocol 2; orch needs 1', 'Luneterm answered for another instance',
    'no terminal: LUNETERM_BIN is not set', 'ctl tab focus: no such tab (exit)']) {
    expect(driverProblem(`orch: ${line}\n`)).toBe(true)
  }
  expect(driverProblem('orch: note: no terminal: x')).toBe(false)
  expect(driverProblem('orch: pa-0123456789ab is already closed')).toBe(false)
  expect(DRIVER_PREFIXES).toHaveLength(6)
  expect(driverBanner("orch: Luneterm's tab control is off\n")).toBe("Luneterm's tab control is off: nothing will be opened.")
  expect(driverBanner('orch: no terminal: LUNETERM_BIN is not set')).toBe('Luneterm is not answering: no terminal: LUNETERM_BIN is not set')
  expect(driverBanner('orch: other')).toBeNull()
})

// -- settings (D14) -------------------------------------------------------------------------------------------------------

test('nextValue: the next step, an outside value to the first step above, past the last to the first', () => {
  expect(nextValue('project_agents_max', 7)).toBe('8')
  expect(nextValue('project_agents_max', 10)).toBe('2')
  expect(nextValue('project_agents_max', 15)).toBe('2')
  expect(nextValue('project_agents_max', 2)).toBe('3')
  expect(nextValue('project_agents_max', 0)).toBe('2')
  expect(nextValue('project_agents_max', null)).toBe('2')
  expect(nextValue('project_agent_idle_min', 45)).toBe('60')
  expect(nextValue('project_agent_idle_min', 30)).toBe('60')
  expect(nextValue('project_agent_idle_min', 120)).toBe('5')
  expect(nextValue('project_agents', 'offer')).toBe('off')
  expect(nextValue('project_agents', 'auto')).toBe('offer')
  expect(nextValue('project_agents', 'off')).toBe('auto')
  expect(nextValue('project_agents', null)).toBe('auto')
  expect(parseSetting('project_agents', 'offer\n')).toBe('offer')
  expect(parseSetting('project_agents', 'maybe')).toBeNull()
  expect(parseSetting('project_agents_max', '6\n')).toBe(6)
  expect(parseSetting('project_agent_idle_min', '--all')).toBeNull()
})

test('Session settings: the next word, the next preset above a threshold, and what a read accepts', () => {
  expect(nextFresh('fresh_resume', 'auto')).toBe('off')
  expect(nextFresh('fresh_resume', 'off')).toBe('suggest')
  expect(nextFresh('fresh_checkpoint', 'suggest')).toBe('auto')
  expect(nextFresh('fresh_adhoc', 'on')).toBe('off')
  expect(nextFresh('fresh_adhoc', 'off')).toBe('on')
  expect(nextFresh('instructions', 'inject')).toBe('file')
  expect(nextFresh('instructions', 'file')).toBe('inject')
  expect(nextFresh('fresh_threshold_k', 150)).toBe('250')
  expect(nextFresh('fresh_threshold_k', 250)).toBe('400')
  expect(nextFresh('fresh_threshold_k', 400)).toBe('150')
  expect(nextFresh('fresh_threshold_k', 300)).toBe('400')
  expect(parseFresh('fresh_resume', 'suggest\n')).toBe('suggest')
  expect(parseFresh('fresh_resume', 'offer')).toBeNull()
  expect(parseFresh('fresh_adhoc', 'on\n')).toBe('on')
  expect(parseFresh('instructions', 'both')).toBeNull()
  expect(parseFresh('fresh_threshold_k', '250\n')).toBe(250)
  expect(parseFresh('fresh_threshold_k', '--all')).toBeNull()
})

// -- add (D12) ---------------------------------------------------------------------------------------------------------------

test('addPath: absolute or ~/ only', () => {
  expect(addPath('/a', '/home/u', false)).toEqual({ ok: true, path: '/a' })
  expect(addPath('  /a/b  ', '/home/u', false)).toEqual({ ok: true, path: '/a/b' })
  expect(addPath('~/a', '/home/u/', false)).toEqual({ ok: true, path: '/home/u/a' })
  expect(addPath('~/a', 'C:\\home\\h', true)).toEqual({ ok: true, path: 'C:/home/h/a' })
  expect(addPath('~/a', null, false)).toEqual({ ok: false, reason: ADD_REFUSED })
  for (const bad of ['a', '-x', '', '   ', '~a', './a', '../a', '/a\nb', '/a\x1b[0m', `/${'x'.repeat(5000)}`]) expect(addPath(bad, '/home/u', false)).toEqual({ ok: false, reason: ADD_REFUSED })
  expect(addPath('C:\\a', null, true)).toEqual({ ok: true, path: 'C:\\a' })
  expect(addPath('C:/a', null, true)).toEqual({ ok: true, path: 'C:/a' })
  expect(addPath('C:\\a', null, false)).toEqual({ ok: false, reason: ADD_REFUSED })
})

// -- argv builders -------------------------------------------------------------------------------------------------------------

test('argv builders: exact argv, and null for any value that failed its pattern', () => {
  const id = aid(1)
  expect(GATE_ARGV).toEqual(['project-agents', 'gate', '--json'])
  expect(LIST_ARGV).toEqual(['project-agents', 'list', '--json'])
  expect(CHECK_LIST_ARGV).toEqual(['project-agents', 'check', 'list', '--json'])
  expect(pollArgv(ME)).toEqual(['project-agents', 'poll', '--session', ME, '--json'])
  expect(focusArgv(id)).toEqual(['project-agents', 'focus', id])
  expect(closeArgv(id)).toEqual(['project-agents', 'close', id])
  expect(closeArgv(id, { force: true, check: ck(1) })).toEqual(['project-agents', 'close', id, '--force', '--check', ck(1)])
  expect(releaseArgv(id)).toEqual(['project-agents', 'release', id, '--all'])
  expect(adoptArgv(OTHER, ME)).toEqual(['project-agents', 'adopt', OTHER, '--caller', ME])
  expect(adoptArgv(OTHER, ME, { check: ck(1) })).toEqual(['project-agents', 'adopt', OTHER, '--caller', ME, '--check', ck(1)])
  expect(adoptArgv(OTHER, ME, { task: 'general', check: ck(1) })).toEqual(['project-agents', 'adopt', OTHER, '--caller', ME, '--task', 'general', '--check', ck(1)])
  expect(openArgv('/work/r', ME, false, { task: 'glyph-cache' })).toEqual(['project-agents', 'open', '/work/r', '--task', 'glyph-cache', '--caller', ME])
  expect(openArgv('/work/r', ME, false)).toEqual(['project-agents', 'open', '/work/r', '--caller', ME])
  expect(openArgv('/work/r', ME, false, { fresh: true })).toEqual(['project-agents', 'open', '/work/r', '--caller', ME, '--new'])
  expect(checkAskArgv('/work/r', { action: 'stop', flag: '--agent', value: id }, ME, false))
    .toEqual(['project-agents', 'check', 'ask', '/work/r', '--for', 'stop', '--agent', id, '--caller', ME, '--no-result', '--json'])
  expect(checkAskArgv('/work/r', { action: 'adopt', flag: '--session', value: OTHER }, ME, false))
    .toEqual(['project-agents', 'check', 'ask', '/work/r', '--for', 'adopt', '--session', OTHER, '--caller', ME, '--no-result', '--json'])
  expect(overrideArgv(ck(1), ME)).toEqual(['project-agents', 'check', 'override', ck(1), '--caller', ME])
  for (const forged of ['--all', '-x', 'pa-0123', '', 'pa-0123456789AB', 'ck-000000000000']) {
    expect(focusArgv(forged)).toBeNull()
    expect(closeArgv(forged)).toBeNull()
    expect(releaseArgv(forged)).toBeNull()
  }
  expect(closeArgv(id, { check: '--force' })).toBeNull()
  expect(adoptArgv('--all', ME)).toBeNull()
  expect(adoptArgv(OTHER, 'me')).toBeNull()
  expect(adoptArgv(OTHER, ME, { task: '-x' })).toBeNull()
  expect(adoptArgv(OTHER, ME, { check: 'ck-1' })).toBeNull()
  expect(openArgv('-x', ME, false)).toBeNull()
  expect(openArgv('relative', ME, false)).toBeNull()
  expect(openArgv('/work/r', ME, false, { task: 'Bad' })).toBeNull()
  expect(openArgv('/work/r', 'x', false)).toBeNull()
  expect(checkAskArgv('--all', { action: 'stop', flag: '--agent', value: id }, ME, false)).toBeNull()
  expect(checkAskArgv('/r', { action: 'stop', flag: '--agent', value: '--all' }, ME, false)).toBeNull()
  expect(checkAskArgv('/r', { action: 'stop', flag: '--branch', value: 'main' }, ME, false)).toBeNull()
  expect(overrideArgv('--all', ME)).toBeNull()
  expect(overrideArgv(ck(1), 'x')).toBeNull()
  expect(pollArgv('x')).toBeNull()
  // no builder prints --ack, reply, forget or send
  const all = [pollArgv(ME), focusArgv(id), closeArgv(id, { force: true, check: ck(1) }), releaseArgv(id), adoptArgv(OTHER, ME), openArgv('/r', ME, false), overrideArgv(ck(1), ME), GATE_ARGV, LIST_ARGV, CHECK_LIST_ARGV].flat()
  for (const word of ['--ack', 'reply', 'forget', 'send']) expect(all).not.toContain(word)
})

// -- what the card draws (M5 step 3) ----------------------------------------------------------------------

test('card kind follows the gate: on (auto or offer), off in the settings, off for want of Luneterm', () => {
  const gate = (json: string) => parseGate(json)!
  expect(cardKind(gate('{"v":1,"value":"auto"}'))).toBe('on')
  expect(cardKind(gate('{"v":1,"value":"offer"}'))).toBe('on')
  expect(cardKind(gate('{"v":1,"value":"off"}'))).toBe('off')
  expect(cardKind(gate('{"v":1,"value":"off","why":"setting"}'))).toBe('off')
  expect(cardKind(gate('{"v":1,"value":"off","why":"no-terminal"}'))).toBe('noterm')
  expect(OFF_TEXT).toBe('Project agents are off. Turn them on in More › Project agents, or run orch setting set project_agents auto.')
  expect(NOTERM_TEXT).toBe('Needs Luneterm. This session runs in another terminal.')
})

test('header and folded words: the question part only when something asks; `?` for an unread max', () => {
  expect(headerWords({ questions: 1, working: 0, open: 3, max: 6 })).toEqual({ questions: '? 1 question', open: '3 of 6 open' })
  expect(headerWords({ questions: 2, working: 0, open: 0, max: null })).toEqual({ questions: '? 2 questions', open: '0 of ? open' })
  expect(headerWords({ questions: 0, working: 0, open: 1, max: 2 }).questions).toBeNull()
  expect(foldedWords({ questions: 1, working: 2, open: 3, max: 6 }, '⠹')).toEqual({ working: '⠹ 2 working', questions: '? 1 question' })
  expect(foldedWords({ questions: 0, working: 0, open: 3, max: 6 }, '⠹')).toEqual({ working: null, questions: null })
  expect(repoTitle('/work/luneterm')).toBe('luneterm')
  expect(repoTitle('C:\\work\\lune\x1b[1mterm\\')).toBe('lune[1mterm')
  expect(repoTitle(null)).toBeNull()
})

test('check lines: what an open check waits for, and the facts of a settled one', () => {
  const party = { kind: 'session', id: OTHER, name: 'lunestats', why: 'changes the same files', ask: OTHER }
  const make = (fields: Raw, state: 'open' | 'clash' | 'clear' = 'open', extra: Partial<ModelInput> = {}) => {
    const checks = parseChecks(checksOf([check(ck(1), { action: 'merge', target: { branch: 'main' }, affected: [party], asked: [{ session_id: OTHER, reply: null }], state, ...fields })]))!
    return model([agent(1)], { checks, ...extra }).checks[0]!
  }
  expect(checkLines(make({}))).toEqual(['asked lunestats if it is changing those files · 1m', 'affected: lunestats — changes the same files'])
  // a stop check does not claim to ask about files
  expect(checkLines(make({ action: 'stop', target: { agent: aid(1) } }))[0]).toBe('asked lunestats · 1m')
  // an open check shows a reply that came; a settled one shows everyone it asked
  expect(checkLines(make({ asked: [{ session_id: OTHER, reply: 'wait' }] }))).toContain('lunestats said wait')
  expect(checkLines(make({}))).not.toContain('lunestats: no answer')
  const clash = checkLines(make({ decided_at: ago(1), blockers: [party], unknown: [{ kind: 'branch', id: 'dev', why: 'not found' }] }, 'clash'))
  expect(clash).toEqual(['clash · 1m', 'affected: lunestats — changes the same files', 'blocked by lunestats — changes the same files', 'not known: dev — not found', 'lunestats: no answer'])
  expect(checkLines(make({ decided_at: ago(1), overridden_at: ago(1), overridden_by: ME }, 'clash'))[0]).toBe('overridden · 1m')
  expect(checkLines(make({ asked: [] }))[0]).toBe('waiting · 1m')
})

test('a closed row can be started only when its repo and task are fit for an argv', () => {
  const closed = (fields: Raw) => model([agent(1, { state: 'closed', closed_reason: 'user', state_at: ago(5), ...fields })]).closed.rows[0]!
  expect(closed({ repo_root: '/work/repo1' }).canStart).toBe(true)
  expect(closed({ repo_root: 'relative/repo' }).canStart).toBe(false)
  expect(closed({ repo_root: '-x' }).canStart).toBe(false)
})
