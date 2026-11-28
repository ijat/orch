// Pure logic of the pane's "Project agents" card: no `$`, no drawing. pane/register.tsx runs the CLI and draws; the
// tests call this file directly.
//
// Everything read from a registry file, a notice or a check comes from other sessions: each parser keeps an entry only
// when it has its shape (ids are checked against their patterns), and every text is passed through `sanitize` before
// the model hands it on to be drawn.

import type { StatusTask } from '../../types'
import { HELD_WORDS, sanitize } from '../pa/lib'
import type { Gate, Poll } from '../pa/lib'
import { elapsed } from './lib'

// -- ids and paths ----------------------------------------------------------------------------------

const AGENT_ID = /^pa-[0-9a-f]{12}$/
const UUID = /^[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}$/
const CHECK_ID = /^ck-[0-9a-f]{12}$/
const TASK_KEY = /^[a-z0-9][a-z0-9-]{0,47}$/
const DRIVE_PATH = /^[A-Za-z]:[\\/]/
const PATH_LIMIT = 4096

export const isAgentId = (value: unknown): value is string => typeof value === 'string' && AGENT_ID.test(value)
export const isUuid = (value: unknown): value is string => typeof value === 'string' && UUID.test(value)
export const isCheckId = (value: unknown): value is string => typeof value === 'string' && CHECK_ID.test(value)
export const isTaskKey = (value: unknown): value is string => typeof value === 'string' && TASK_KEY.test(value)

const isRecord = (value: unknown): value is Record<string, unknown> => typeof value === 'object' && value !== null && !Array.isArray(value)
const isStr = (value: unknown): value is string => typeof value === 'string'

// A path that may be handed to the CLI: absolute (`/…`, or `X:\` or `X:/` on Windows), no control character and not long.
export function isPath(value: unknown, windows: boolean): value is string {
  if (typeof value !== 'string' || value.length === 0 || value.length > PATH_LIMIT || sanitize(value, PATH_LIMIT + 1) !== value) return false
  return value.startsWith('/') || (windows && DRIVE_PATH.test(value))
}

// A path as it is compared: `\` as `/`, no trailing `/`, lower case on Windows (its file names do not tell cases apart).
export function normPath(path: string, windows: boolean): string {
  let out = path.replace(/\\/g, '/')
  while (out.length > 1 && out.endsWith('/')) out = out.slice(0, -1)
  return windows ? out.toLowerCase() : out
}

// The repo root from `git rev-parse --path-format=absolute --git-common-dir`: its first line without a trailing `/.git`;
// null when git printed nothing, or a common dir that is not a `.git` folder (a bare repo has no checkout to compare).
export function repoOf(gitStdout: string, windows: boolean): string | null {
  const line = (gitStdout.split('\n')[0] ?? '').trim()
  if (line === '' || !isPath(line, windows)) return null
  const flat = line.replace(/\\/g, '/').replace(/\/+$/, '')
  if (!flat.endsWith('/.git')) return null
  const root = flat.slice(0, -'/.git'.length)
  return root === '' ? null : root
}

export const sameRepo = (a: string | null, b: string | null, windows: boolean) => a !== null && b !== null && normPath(a, windows) === normPath(b, windows)

const baseName = (path: string) => path.replace(/\\/g, '/').replace(/\/+$/, '').split('/').pop() ?? path

// -- the answers the card reads ----------------------------------------------------------------------

export type PaOwner = { sessionId: string; agentId: string | null }
export type PaQuestion = { kind: string; text: string }
export type PaAgent = {
  id: string; sessionId: string; task: string; name: string; origin: 'opened' | 'adopted'; repoRoot: string
  root: { sessionId: string; repoRoot: string } | null
  owners: PaOwner[]; state: string; stateAt: string | null; servedAt: string | null
  question: PaQuestion | null; closedReason: string | null
  byOrch: boolean // the terminal's tab was opened by orch (counts toward the cap)
  shown: string; twin: boolean; live: boolean | null; closeBlocked: string | null
}
export type PaUnmanaged = { sessionId: string; name: string; cwd: string; adoptable: boolean }
export type PaList = { agents: PaAgent[]; sessions: string; unmanaged: PaUnmanaged[] | null; unreadable: number }

const STATES = ['starting', 'adopting', 'working', 'idle', 'question', 'closed']
const BUSY_SHOWN = ['starting', 'adopting', 'working', 'question']

function parseObject(stdout: string): Record<string, unknown> | null {
  try {
    const data: unknown = JSON.parse(stdout)
    return isRecord(data) ? data : null
  } catch {
    return null
  }
}

function parseAgent(raw: unknown): PaAgent | null {
  if (!isRecord(raw) || !isAgentId(raw.id) || !isUuid(raw.session_id) || !isTaskKey(raw.task) || !isStr(raw.state) || !STATES.includes(raw.state)
    || (raw.origin !== 'opened' && raw.origin !== 'adopted') || !isStr(raw.repo_root) || raw.repo_root === '' || !Array.isArray(raw.owners)
    || !isRecord(raw.terminal) || typeof raw.terminal.by_orch !== 'boolean' || !isRecord(raw.derived) || !isStr(raw.derived.shown)) return null
  const owners: PaOwner[] = []
  for (const o of raw.owners) {
    if (!isRecord(o) || !isUuid(o.session_id) || !(o.agent_id === null || isAgentId(o.agent_id))) return null
    owners.push({ sessionId: o.session_id, agentId: o.agent_id })
  }
  let root: PaAgent['root'] = null
  if (raw.root !== null && raw.root !== undefined) {
    if (!isRecord(raw.root) || !isUuid(raw.root.session_id) || !isStr(raw.root.repo_root)) return null
    root = { sessionId: raw.root.session_id, repoRoot: raw.root.repo_root }
  }
  const asked = raw.question
  const question = isRecord(asked) && isStr(asked.text) ? { kind: isStr(asked.kind) ? asked.kind : '', text: asked.text } : null
  const blocked = raw.derived.close_blocked
  return {
    id: raw.id, sessionId: raw.session_id, task: raw.task, name: isStr(raw.name) ? raw.name : '', origin: raw.origin, repoRoot: raw.repo_root, root, owners,
    state: raw.state, stateAt: isStr(raw.state_at) ? raw.state_at : null, servedAt: isStr(raw.served_at) ? raw.served_at : null, question,
    closedReason: isStr(raw.closed_reason) ? raw.closed_reason : null, byOrch: raw.terminal.by_orch,
    shown: raw.derived.shown, twin: raw.derived.twin === true, live: typeof raw.derived.live === 'boolean' ? raw.derived.live : null,
    closeBlocked: isRecord(blocked) && isStr(blocked.why) ? blocked.why : null,
  }
}

function unmanagedOf(raw: unknown[]): PaUnmanaged[] {
  const out: PaUnmanaged[] = []
  for (const u of raw) {
    if (isRecord(u) && isStr(u.session_id) && u.session_id !== '') {
      out.push({ sessionId: u.session_id, name: isStr(u.name) ? u.name : '', cwd: isStr(u.cwd) ? u.cwd : '', adoptable: u.adoptable !== false })
    }
  }
  return out
}

// `open`'s exit 4: stdout is `{"unmanaged":[…]}`, the live sessions already open in that folder; null when it is not that.
export function parseOpenUnmanaged(stdout: string): PaUnmanaged[] | null {
  const data = parseObject(stdout)
  return data && Array.isArray(data.unmanaged) ? unmanagedOf(data.unmanaged) : null
}

// `list --json`: one object with `agents`, `unmanaged` (an array, or null when the sessions are unknown) and `unreadable`
// (the unreadable files' names, or a count). An agent without its shape is left out; so is an unmanaged entry.
export function parseList(stdout: string): PaList | null {
  const data = parseObject(stdout)
  if (!data || data.v !== 1 || !Array.isArray(data.agents)) return null
  const agents = data.agents.map(parseAgent).filter((a): a is PaAgent => a !== null)
  const unmanaged = Array.isArray(data.unmanaged) ? unmanagedOf(data.unmanaged) : null
  const unreadable = Array.isArray(data.unreadable) ? data.unreadable.length : typeof data.unreadable === 'number' && data.unreadable > 0 ? Math.floor(data.unreadable) : 0
  return { agents, sessions: isStr(data.sessions) ? data.sessions : '', unmanaged, unreadable }
}

export type CheckState = 'open' | 'clear' | 'clash'
export type CheckParty = { kind: string; id: string; name: string; why: string; ask: string | null }
export type PaCheck = {
  id: string; by: string; repo: string; action: string; target: string
  asked: { sessionId: string; reply: string | null }[]
  affected: CheckParty[]; blockers: CheckParty[]; unknown: { kind: string; id: string; why: string }[]
  state: CheckState; created: string; decidedAt: string | null; overriddenAt: string | null; overriddenBy: string | null
}

const ACTIONS = ['merge', 'push', 'forget', 'stop', 'adopt']
const REPLIES = ['ok', 'wait', 'stop']

function parseParty(raw: unknown): CheckParty | null {
  if (!isRecord(raw) || !isStr(raw.kind) || !isStr(raw.id) || !isStr(raw.name) || !isStr(raw.why)) return null
  return { kind: raw.kind, id: raw.id, name: raw.name, why: raw.why, ask: isUuid(raw.ask) ? raw.ask : null }
}

function parseCheck(raw: unknown): PaCheck | null {
  if (!isRecord(raw) || !isCheckId(raw.id) || !isUuid(raw.by) || !isStr(raw.repo) || !isStr(raw.action) || !ACTIONS.includes(raw.action)
    || !isRecord(raw.target) || (raw.state !== 'open' && raw.state !== 'clear' && raw.state !== 'clash') || !isStr(raw.created)
    || !Array.isArray(raw.asked) || !Array.isArray(raw.affected) || !Array.isArray(raw.blockers) || !Array.isArray(raw.unknown)) return null
  const targets = Object.values(raw.target)
  if (targets.length !== 1 || !isStr(targets[0])) return null
  const asked: PaCheck['asked'] = []
  for (const a of raw.asked) {
    if (!isRecord(a) || !isUuid(a.session_id) || !(a.reply === null || (isStr(a.reply) && REPLIES.includes(a.reply)))) return null
    asked.push({ sessionId: a.session_id, reply: a.reply })
  }
  const affected = raw.affected.map(parseParty)
  const blockers = raw.blockers.map(parseParty)
  if (affected.includes(null) || blockers.includes(null)) return null
  const unknown: PaCheck['unknown'] = []
  for (const u of raw.unknown) {
    if (!isRecord(u) || !isStr(u.kind) || !isStr(u.id) || !isStr(u.why)) return null
    unknown.push({ kind: u.kind, id: u.id, why: u.why })
  }
  return {
    id: raw.id, by: raw.by, repo: raw.repo, action: raw.action, target: targets[0], asked, affected: affected as CheckParty[], blockers: blockers as CheckParty[],
    unknown, state: raw.state, created: raw.created, decidedAt: isStr(raw.decided_at) ? raw.decided_at : null,
    overriddenAt: isStr(raw.overridden_at) ? raw.overridden_at : null, overriddenBy: isUuid(raw.overridden_by) ? raw.overridden_by : null,
  }
}

// `check ask --json`: the one check record it made.
export function parseCheckRecord(stdout: string): PaCheck | null {
  const data = parseObject(stdout)
  return data ? parseCheck(data) : null
}

// `check list --json`: `checks` as the CLI prints them (newest first). A check without its shape is left out.
export function parseChecks(stdout: string): PaCheck[] | null {
  const data = parseObject(stdout)
  if (!data || data.v !== 1 || !Array.isArray(data.checks)) return null
  return data.checks.map(parseCheck).filter((c): c is PaCheck => c !== null)
}

// -- settings ----------------------------------------------------------------------------------------

export type PaSettings = { mode: 'auto' | 'offer' | 'off' | null; max: number | null; idleMin: number | null }
export const NO_SETTINGS: PaSettings = { mode: null, max: null, idleMin: null }

export type SettingName = 'project_agents' | 'project_agents_max' | 'project_agent_idle_min'
export const SETTING_NAMES: SettingName[] = ['project_agents', 'project_agents_max', 'project_agent_idle_min']
const MODES = ['auto', 'offer', 'off']
const MAX_STEPS = [2, 3, 4, 6, 8, 10]
const IDLE_STEPS = [5, 10, 15, 30, 60, 120]

// `orch setting get <name>`'s stdout, as the pane keeps it; null when it is not a value of that setting.
export function parseSetting(name: SettingName, stdout: string): 'auto' | 'offer' | 'off' | number | null {
  const text = stdout.trim()
  if (name === 'project_agents') return text === 'auto' || text === 'offer' || text === 'off' ? text : null
  return /^[0-9]{1,4}$/.test(text) ? Number(text) : null
}

// The value the next press sets (D14): the next of auto, offer, off; a number goes to the first step above it, past the last
// to the first. A value outside the steps is shown as it is, and the press goes on from there.
export function nextValue(name: SettingName, current: string | number | null): string {
  if (name === 'project_agents') {
    const at = MODES.indexOf(String(current))
    return MODES[(at + 1) % MODES.length]!
  }
  const steps = name === 'project_agents_max' ? MAX_STEPS : IDLE_STEPS
  const n = typeof current === 'number' ? current : Number(current)
  const above = Number.isFinite(n) ? steps.find(s => s > n) : undefined
  return String(above ?? steps[0]!)
}

// -- refusals the pane classifies (D5) -------------------------------------------------------------------
// The CLI prints `orch: <text>` on stderr. These prefixes are the CLI's own wording; tests/python/test_pa_check.py reads
// this file and asserts the CLI's stderr starts with them, so a rewording there fails a test instead of silently
// turning the route off.

export const NEEDS_CHECK = 'this needs a clear clash check'
export const BUSY_BELOW = 'has busy agents below it'
export const DRIVER_OFF = "Luneterm's tab control is off"
export const DRIVER_PREFIXES = [
  'no usable terminal:',
  'Luneterm speaks control protocol ',
  "Luneterm's tab control is off",
  'Luneterm answered for another instance',
  'no terminal:',
  'ctl ',
]

const unOrch = (line: string) => (line.startsWith('orch: ') ? line.slice('orch: '.length) : line)

// The first line of a refusal, without `orch: `, cleaned: what the pane shows under the row.
export function refusalLine(stderr: string): string {
  const first = stderr.split('\n').map(l => l.trim()).find(l => l !== '') ?? ''
  return sanitize(unOrch(first), 200)
}

export const needsCheck = (stderr: string) => unOrch(stderr.trimStart()).startsWith(NEEDS_CHECK)
// `<agent id> has busy agents below it: …`
export const busyBelow = (stderr: string) => {
  const text = unOrch(stderr.trimStart())
  return AGENT_ID.test(text.slice(0, 15)) && text.slice(15).startsWith(` ${BUSY_BELOW}`)
}
export const driverProblem = (stderr: string) => DRIVER_PREFIXES.some(p => unOrch(stderr.trimStart()).startsWith(p))

// The card banner of a driver-family refusal (D4).
export function driverBanner(stderr: string): string | null {
  if (!driverProblem(stderr)) return null
  const line = refusalLine(stderr)
  return line.startsWith(DRIVER_OFF) ? "Luneterm's tab control is off: nothing will be opened." : `Luneterm is not answering: ${sanitize(line, 120)}`
}

// -- the add-a-project path (D12) ------------------------------------------------------------------

export type AddPath = { ok: true; path: string } | { ok: false; reason: string }
export const ADD_REFUSED = 'Type an absolute folder path, or one that starts with ~/'

// A typed path: absolute, or `~/…` (expanded from `home`); anything else is refused with one line, and nothing runs.
export function addPath(input: string, home: string | null, windows: boolean): AddPath {
  const text = input.trim()
  if (text.startsWith('~/')) {
    if (!home) return { ok: false, reason: ADD_REFUSED }
    const base = home.replace(/\\/g, '/').replace(/\/+$/, '')
    const path = `${base}/${text.slice(2)}`
    return isPath(path, windows) ? { ok: true, path } : { ok: false, reason: ADD_REFUSED }
  }
  return isPath(text, windows) ? { ok: true, path: text } : { ok: false, reason: ADD_REFUSED }
}

// -- argv builders ------------------------------------------------------------------------------------
// Every one returns the argv after `orch`, or null when a value failed its pattern (so nothing can start with `-`
// or carry a forged id). The pane runs only what these build; none builds `--ack`, `check reply`, `forget` or `send`.

const PA = 'project-agents'

export const focusArgv = (id: string): string[] | null => (isAgentId(id) ? [PA, 'focus', id] : null)

export function closeArgv(id: string, opts: { force?: boolean; check?: string | null } = {}): string[] | null {
  if (!isAgentId(id) || (opts.check != null && !isCheckId(opts.check))) return null
  return [PA, 'close', id, ...(opts.force ? ['--force'] : []), ...(opts.check ? ['--check', opts.check] : [])]
}

export const releaseArgv = (id: string): string[] | null => (isAgentId(id) ? [PA, 'release', id, '--all'] : null)

export function adoptArgv(sessionId: string, me: string, opts: { check?: string | null; task?: string | null } = {}): string[] | null {
  if (!isUuid(sessionId) || !isUuid(me) || (opts.check != null && !isCheckId(opts.check)) || (opts.task != null && !isTaskKey(opts.task))) return null
  return [PA, 'adopt', sessionId, '--caller', me, ...(opts.task ? ['--task', opts.task] : []), ...(opts.check ? ['--check', opts.check] : [])]
}

// Start a closed agent (`task` given) or add a project (the task is left to the CLI's default); `fresh` adds `--new`.
export function openArgv(path: string, me: string, windows: boolean, opts: { task?: string | null; fresh?: boolean } = {}): string[] | null {
  if (!isPath(path, windows) || !isUuid(me) || (opts.task != null && !isTaskKey(opts.task))) return null
  return [PA, 'open', path, ...(opts.task ? ['--task', opts.task] : []), '--caller', me, ...(opts.fresh ? ['--new'] : [])]
}

export type CheckTarget = { action: 'stop' | 'adopt' | 'forget' | 'merge' | 'push'; flag: '--agent' | '--session' | '--branch'; value: string }

export function checkAskArgv(repo: string, target: CheckTarget, me: string, windows: boolean): string[] | null {
  if (!isPath(repo, windows) || !isUuid(me)) return null
  const ok = (target.flag === '--agent' && isAgentId(target.value)) || (target.flag === '--session' && isUuid(target.value))
  if (!ok || !ACTIONS.includes(target.action)) return null
  return [PA, 'check', 'ask', repo, '--for', target.action, target.flag, target.value, '--caller', me, '--json']
}

// The one place a `check override` argv is built; its one caller is the `Go ahead anyway` button's press (step 4).
export const overrideArgv = (checkId: string, me: string): string[] | null => (isCheckId(checkId) && isUuid(me) ? [PA, 'check', 'override', checkId, '--caller', me] : null)

// The argv of the per-tick reads, and of the settings reads.
export const GATE_ARGV = [PA, 'gate', '--json']
export const LIST_ARGV = [PA, 'list', '--json']
export const CHECK_LIST_ARGV = [PA, 'check', 'list', '--json']
export const pollArgv = (me: string): string[] | null => (isUuid(me) ? [PA, 'poll', '--session', me, '--json'] : null)
export const settingGetArgv = (name: SettingName): string[] => ['setting', 'get', name]

// -- the card's model -------------------------------------------------------------------------------------

const MINUTE = 60000
const ALERT_WINDOW_MS = 24 * 60 * MINUTE
const CHECK_SHOWN_MS = 10 * MINUTE
export const ALERTS_SHOWN = 3
export const CLOSED_SHOWN = 3
export const SUGGESTIONS_SHOWN = 5

const time = (iso: string | null): number | null => {
  if (iso === null) return null
  const t = Date.parse(iso)
  return Number.isNaN(t) ? null : t
}

const busyShown = (a: PaAgent) => BUSY_SHOWN.includes(a.shown)

export type AgentRow = {
  id: string; sessionId: string; task: string
  label: string // the task; `repo · task` for a child in another repo than its owner
  shown: string; age: string | null
  right: string // `working 4m`, `stalled`, …
  warnings: string[] // close_blocked, twin and not-running words (drawn in the warning colour)
  questionText: string | null
  opener: string // `opened by this session`, `yours, adopted`, …
  closes: string | null // `closes in 18m` or `closes soon`
  waiting: string | null // `waiting on <child task>`
  second: string // opener, then closes or waiting
  adopted: boolean
  taskAgents: StatusTask[] // the running roles of the tasks this agent drives (D2)
  children: AgentRow[]
}
export type RepoGroup = { repo: string; title: string; rows: AgentRow[] }
export type ClosedRow = { id: string; task: string; repoRoot: string; label: string; closedAgo: string | null; reason: string | null; canStart: boolean }
export type UnmanagedRow = { sessionId: string; name: string; cwd: string; canAdopt: boolean; reason: string | null }
export type AlertLine = { kind: string; icon: string; text: string; age: string | null }
export type CheckRow = {
  id: string; action: string; state: 'open' | 'clash' | 'clear' | 'overridden'; headline: string; age: string | null; own: boolean
  status: string // `waiting`, `clash`, `clear`, or `overridden · <age>`
  asked: { name: string; reply: string }[]
  affected: { name: string; why: string }[]; blockers: { name: string; why: string }[]; unknown: { name: string; why: string }[]
}
export type Model = {
  header: { questions: number; working: number; open: number; max: number | null }
  alerts: { shown: AlertLine[]; more: number }
  checks: CheckRow[]
  groups: RepoGroup[]
  unmanaged: { rows: UnmanagedRow[]; note: string | null; unreadable: string | null }
  closed: { rows: ClosedRow[]; more: number }
  suggestions: { path: string; name: string }[]
}

export type ModelInput = {
  list: PaList | null; poll: Poll | null; checks: PaCheck[] | null; tasks: StatusTask[]
  me: string; myRepo: string | null; windows: boolean; settings: PaSettings; now: number
  pinnedCheck?: string | null // the check of the pane's own pending action: it stays while the action waits on it
}

const WARNING_WORDS: Record<string, string> = { 'last-tab': 'last tab: close it by hand', 'tab-mismatch': 'tab mismatch', 'tab-missing': 'tab missing' }

export function closedReasonWords(reason: string | null): string | null {
  if (reason === null || reason === '') return null
  if (reason === 'self') return 'closed after being idle'
  if (reason === 'user') return 'closed by you'
  if (reason === 'force') return 'stopped'
  if (reason === 'tab-gone') return 'its tab was closed'
  if (reason.startsWith('open-failed')) {
    const rest = sanitize(reason.replace(/^open-failed:?\s*/, ''), 100)
    return `did not open: ${rest}; a tab may still be open`
  }
  return sanitize(reason, 60)
}

// The agents the card shows (D1), among every record of the list.
export function inScope(list: PaList, me: string, myRepo: string | null, windows: boolean): PaAgent[] {
  return list.agents.filter(a => a.root?.sessionId === me || (a.root !== null && sameRepo(a.root.repoRoot, myRepo, windows)) || a.owners.some(o => o.sessionId === me))
}

function descendantsBusy(children: Map<string, PaAgent[]>, from: PaAgent): boolean {
  const seen = new Set<string>([from.id])
  const queue = [...(children.get(from.id) ?? [])]
  while (queue.length > 0) {
    const next = queue.shift()!
    if (seen.has(next.id)) continue
    seen.add(next.id)
    if (next.state !== 'closed' && busyShown(next)) return true
    queue.push(...(children.get(next.id) ?? []))
  }
  return false
}

export function cardModel(input: ModelInput): Model {
  const { list, poll, tasks, me, myRepo, windows, settings, now } = input
  const agents = list?.agents ?? []
  const byId = new Map(agents.map(a => [a.id, a]))
  const scoped = list ? inScope(list, me, myRepo, windows) : []
  const live = scoped.filter(a => a.state !== 'closed')
  const liveIds = new Set(live.map(a => a.id))

  // Children of every record, over the whole list (a busy agent below counts wherever it sits).
  const childrenOf = new Map<string, PaAgent[]>()
  for (const a of agents) {
    if (a.state === 'closed') continue
    for (const o of a.owners) if (o.agentId !== null) childrenOf.set(o.agentId, [...(childrenOf.get(o.agentId) ?? []), a])
  }

  const row = (a: PaAgent, parent: PaAgent | null): AgentRow => {
    const age = elapsed(a.stateAt, now)
    const pending = a.shown === 'stalled' || a.shown === 'starting' || a.shown === 'adopting'
    const warnings: string[] = []
    if (a.closeBlocked !== null) warnings.push(WARNING_WORDS[a.closeBlocked] ?? sanitize(a.closeBlocked, 40))
    if (a.twin) warnings.push('runs twice')
    if (a.live === false && a.state !== 'closed') warnings.push('not running')
    const first = a.owners[0]
    const extra = a.owners.length > 1 ? ` · +${a.owners.length - 1}` : ''
    let opener: string
    if (a.origin === 'adopted') opener = 'yours, adopted'
    else if (first && first.agentId === null && first.sessionId === me) opener = `opened by this session${extra}`
    else if (first && first.agentId !== null && byId.has(first.agentId)) opener = `opened by ${sanitize(byId.get(first.agentId)!.task, 48)}${extra}`
    else opener = `opened by another session${extra}`
    const below = childrenOf.get(a.id) ?? []
    const busyChild = below.find(c => busyShown(c) || descendantsBusy(childrenOf, c))
    const nothingBusy = busyChild === undefined
    let closes: string | null = null
    const since = time(a.stateAt)
    if (a.shown === 'idle' && settings.idleMin !== null && since !== null && nothingBusy && (a.origin === 'opened' || a.servedAt !== null)) {
      const left = settings.idleMin - Math.floor((now - since) / MINUTE)
      closes = left <= 0 ? 'closes soon' : `closes in ${left}m`
    }
    const waiting = busyChild ? `waiting on ${sanitize(busyChild.task, 48)}` : null
    const label = parent !== null && !sameRepo(parent.repoRoot, a.repoRoot, windows) ? `${sanitize(baseName(a.repoRoot), 48)} · ${sanitize(a.task, 48)}` : sanitize(a.task, 48)
    return {
      id: a.id, sessionId: a.sessionId, task: sanitize(a.task, 48), label, shown: a.shown, age: pending ? null : age,
      right: pending || age === null ? a.shown : `${a.shown} ${age}`,
      warnings, questionText: a.shown === 'question' && a.question ? sanitize(a.question.text, 200) : null,
      opener, closes, waiting, second: [opener, closes ?? waiting].filter(Boolean).join(' · '), adopted: a.origin === 'adopted',
      taskAgents: tasks.filter(t => t.driver === a.sessionId && t.running.roles.length > 0), children: [],
    }
  }

  // The tree: a record with no owner agent among the shown ones is top-level; the rest nest under their owner. A visited set
  // ends a hand-made cycle, and a record left over by one is promoted to top-level, so each shows once.
  const visited = new Set<string>()
  const sorted = [...live].sort((x, y) => x.task.localeCompare(y.task) || x.id.localeCompare(y.id))
  const build = (a: PaAgent, parent: PaAgent | null): AgentRow => {
    visited.add(a.id)
    const out = row(a, parent)
    for (const c of sorted) {
      if (!visited.has(c.id) && c.owners.some(o => o.agentId === a.id)) out.children.push(build(c, a))
    }
    return out
  }
  const isTop = (a: PaAgent) => !a.owners.some(o => o.agentId !== null && liveIds.has(o.agentId))
  const tops: { agent: PaAgent; row: AgentRow }[] = []
  for (const a of sorted) if (isTop(a) && !visited.has(a.id)) tops.push({ agent: a, row: build(a, null) })
  for (const a of sorted) if (!visited.has(a.id)) tops.push({ agent: a, row: build(a, null) })

  const groupsByRepo = new Map<string, RepoGroup>()
  for (const { agent, row: r } of tops) {
    const key = normPath(agent.repoRoot, windows)
    const group = groupsByRepo.get(key) ?? { repo: agent.repoRoot, title: sanitize(baseName(agent.repoRoot), 60), rows: [] }
    group.rows.push(r)
    groupsByRepo.set(key, group)
  }
  const groups = [...groupsByRepo.values()].sort((a, b) => a.title.localeCompare(b.title) || a.repo.localeCompare(b.repo))

  const closed = scoped.filter(a => a.state === 'closed').sort((a, b) => (time(b.stateAt) ?? 0) - (time(a.stateAt) ?? 0) || a.id.localeCompare(b.id))
  const closedRows: ClosedRow[] = closed.slice(0, CLOSED_SHOWN).map(a => {
    const when = elapsed(a.stateAt, now)
    return {
      id: a.id, task: sanitize(a.task, 48), repoRoot: a.repoRoot, label: `${sanitize(baseName(a.repoRoot), 48)} · ${sanitize(a.task, 48)}`,
      closedAgo: when === null ? null : `closed ${when} ago`, reason: closedReasonWords(a.closedReason),
      canStart: isPath(a.repoRoot, windows) && isTaskKey(a.task), // `start` is `open <repo_root> --task <task>`: both must be fit for an argv
    }
  })

  // The header: shown records asking a question; the cap counts every record on the machine that orch opened and has not closed.
  const header = {
    questions: live.filter(a => a.shown === 'question').length,
    working: live.filter(a => a.shown === 'working').length,
    open: agents.filter(a => a.state !== 'closed' && a.byOrch).length,
    max: settings.max,
  }

  // The user's own sessions that orch does not manage, leaving this session out (D1's note on `unmanaged`).
  const unmanagedRows: UnmanagedRow[] = []
  for (const u of list?.unmanaged ?? []) {
    if (u.sessionId === me) continue
    const here = myRepo !== null && u.cwd !== '' && (normPath(u.cwd, windows) === normPath(myRepo, windows) || normPath(u.cwd, windows).startsWith(`${normPath(myRepo, windows)}/`))
    const reason = !u.adoptable ? "part of an agent's chain" : here ? 'in this repo' : null
    unmanagedRows.push({ sessionId: u.sessionId, name: sanitize(u.name, 60) || 'unnamed session', cwd: sanitize(u.cwd, 200), canAdopt: reason === null && isUuid(u.sessionId), reason })
  }
  const unmanaged = {
    rows: unmanagedRows,
    note: list !== null && list.unmanaged === null ? "Claude Code's session files cannot be read" : null,
    unreadable: list !== null && list.unreadable > 0 ? `${list.unreadable} agent ${list.unreadable === 1 ? 'record cannot' : 'records cannot'} be read` : null,
  }

  // Alerts (D13): a held message first (it waits on something now), then the notices of the last 24 hours, newest first.
  const lines: AlertLine[] = []
  for (const h of poll?.held ?? []) {
    const why = HELD_WORDS[h.reason] ?? sanitize(h.reason, 60)
    lines.push({ kind: 'held', icon: '!', text: `${sanitize(h.name, 60) || 'another session'}'s message waits: ${why}`, age: null })
  }
  const notices = (poll?.notices ?? [])
    .map(n => ({ n, at: time(n.at) }))
    .filter(x => x.at !== null && now - x.at <= ALERT_WINDOW_MS)
    .sort((a, b) => b.at! - a.at! || b.n.seq - a.n.seq)
  for (const { n } of notices) {
    const name = sanitize(n.name, 60) || 'an agent'
    const text = n.kind === 'question' ? `${name} asked a question` : n.kind === 'closed-idle' ? `${name} closed after being idle` : sanitize(n.text, 200)
    lines.push({ kind: n.kind, icon: n.kind === 'question' ? '?' : n.kind === 'closed-idle' ? '✓' : '!', text, age: elapsed(n.at, now) })
  }

  // Clash checks (D10): by this session or by a session of a record the card shows; open ones, settled ones for ten minutes, and the check of
  // the pane's own pending action for as long as it is pending (its `Go ahead anyway` and `Cancel` are drawn on that row).
  const mine = new Set([me, ...scoped.map(a => a.sessionId)])
  const names = (c: PaCheck, id: string) => {
    const party = [...c.affected, ...c.blockers].find(p => p.ask === id)
    return sanitize(party?.name ?? id.slice(0, 8), 60)
  }
  const checks: CheckRow[] = []
  for (const c of input.checks ?? []) {
    if (!mine.has(c.by)) continue
    const state = c.overriddenAt !== null ? 'overridden' : c.state
    const settled = time(c.overriddenAt) ?? time(c.decidedAt) ?? time(c.created)
    if (state !== 'open' && c.id !== input.pinnedCheck && (settled === null || now - settled > CHECK_SHOWN_MS)) continue
    const words = checkWords(c, byId)
    const headline = state === 'open' ? `Waiting: ${words}` : state === 'clash' ? `Clash: ${words}` : state === 'clear' ? `Clear: ${words}` : `Overridden: ${words}`
    checks.push({
      id: c.id, action: c.action, state, headline, age: elapsed(c.created, now), own: c.by === me,
      status: state === 'overridden' ? `overridden · ${elapsed(c.overriddenAt, now) ?? '?'}` : state === 'open' ? 'waiting' : state,
      asked: c.asked.map(a => ({ name: names(c, a.sessionId), reply: a.reply ?? 'no answer' })),
      affected: c.affected.map(p => ({ name: sanitize(p.name, 60), why: sanitize(p.why, 120) })),
      blockers: c.blockers.map(p => ({ name: sanitize(p.name, 60), why: sanitize(p.why, 120) })),
      unknown: c.unknown.map(u => ({ name: sanitize(u.id, 60), why: sanitize(u.why, 120) })),
    })
  }

  // Suggestions for Add (D12): repos the registry knows that the card does not show, newest first.
  const shownRepos = new Set(scoped.map(a => normPath(a.repoRoot, windows)))
  if (myRepo !== null) shownRepos.add(normPath(myRepo, windows))
  const latest = new Map<string, { path: string; at: number }>()
  for (const a of agents) {
    const key = normPath(a.repoRoot, windows)
    if (shownRepos.has(key) || !isPath(a.repoRoot, windows)) continue
    const at = time(a.stateAt) ?? 0
    const have = latest.get(key)
    if (!have || at > have.at) latest.set(key, { path: a.repoRoot, at })
  }
  const suggestions = [...latest.values()].sort((a, b) => b.at - a.at || a.path.localeCompare(b.path)).slice(0, SUGGESTIONS_SHOWN)
    .map(s => ({ path: s.path, name: sanitize(baseName(s.path), 60) }))

  return {
    header,
    alerts: { shown: lines.slice(0, ALERTS_SHOWN), more: Math.max(0, lines.length - ALERTS_SHOWN) },
    checks, groups, unmanaged, closed: { rows: closedRows, more: Math.max(0, closed.length - CLOSED_SHOWN) }, suggestions,
  }
}

// What a check is about, in words: `merge into main in luneterm`, `stop tab-labels`, `adopt <session>`.
function checkWords(c: PaCheck, byId: Map<string, PaAgent>): string {
  const repo = sanitize(baseName(c.repo), 60)
  const target = sanitize(c.target, 60)
  if (c.action === 'merge') return `merge ${target} in ${repo}`
  if (c.action === 'push') return `push ${target} in ${repo}`
  if (c.action === 'stop' || c.action === 'forget') {
    const agent = byId.get(c.target)
    return `${c.action} ${agent ? sanitize(agent.task, 48) : target}`
  }
  return `adopt ${target.slice(0, 8)}`
}

// -- what the card draws (step 3) -------------------------------------------------------------------------
// Words and small decisions the drawing needs; register.tsx draws them, the tests assert them here.

export type CardKind = 'off' | 'noterm' | 'on'
// The card's state from `gate --json`: on (auto or offer), off in the settings, or off because the session is not in Luneterm.
export const cardKind = (gate: Gate): CardKind => (gate.on ? 'on' : gate.why === 'no-terminal' ? 'noterm' : 'off')

export const OFF_TEXT = 'Project agents are off. Turn them on in More › Project agents, or run orch setting set project_agents auto.'
export const NOTERM_TEXT = 'Needs Luneterm. This session runs in another terminal.'

const plural = (n: number, word: string) => `${n} ${word}${n === 1 ? '' : 's'}`

// The folder name of this session's repo, as the open header shows it; null when the repo is unknown.
export const repoTitle = (repo: string | null): string | null => (repo === null ? null : sanitize(baseName(repo), 60) || null)

// Open header, right side: `? 1 question` (only when something asks) and `<k> of <max> open` (`?` when the max is unread).
export function headerWords(h: Model['header']): { questions: string | null; open: string } {
  return { questions: h.questions > 0 ? `? ${plural(h.questions, 'question')}` : null, open: `${h.open} of ${h.max ?? '?'} open` }
}

// Folded header, right side: `<spin> <n> working` and `? <n> question(s)`, each only when non-zero.
export function foldedWords(h: Model['header'], spin: string): { working: string | null; questions: string | null } {
  return { working: h.working > 0 ? `${spin} ${h.working} working` : null, questions: h.questions > 0 ? `? ${plural(h.questions, 'question')}` : null }
}

// The lines under a check's headline: what it waits for or decided, then the facts (D10).
export function checkLines(c: CheckRow): string[] {
  const when = c.age ? ` · ${c.age}` : ''
  const out: string[] = []
  if (c.state === 'open') {
    const names = c.asked.map(a => a.name).join(', ')
    const about = c.action === 'merge' || c.action === 'push' ? ' if it is changing those files' : ''
    out.push(c.asked.length > 0 ? `asked ${names}${about}${when}` : `waiting${when}`)
  } else {
    out.push(c.state === 'overridden' ? c.status : `${c.status}${when}`)
  }
  for (const p of c.affected) out.push(`affected: ${p.name}${p.why ? ` — ${p.why}` : ''}`)
  for (const p of c.blockers) out.push(`blocked by ${p.name}${p.why ? ` — ${p.why}` : ''}`)
  for (const u of c.unknown) out.push(`not known: ${u.name}${u.why ? ` — ${u.why}` : ''}`)
  // An open check shows only the replies that came; a settled one shows everyone it asked.
  for (const a of c.asked) {
    if (c.state === 'open' && a.reply === 'no answer') continue
    out.push(a.reply === 'no answer' ? `${a.name}: no answer` : `${a.name} said ${a.reply}`)
  }
  return out
}

// What a button press asks of the pane (step 4 runs it). Every id in it has passed its pattern.
export type PaPress =
  | { kind: 'focus' | 'stop' | 'release' | 'start'; id: string }
  | { kind: 'adopt'; sessionId: string; cwd: string; task?: string }
  | { kind: 'add'; path: string }
  | { kind: 'typed'; text: string }

// -- the actions (step 4) ---------------------------------------------------------------------------------
// What a press runs and the route it may take. Pure: register.tsx runs the CLI, keeps the one action and draws it.

export const ADOPT_NO_MODE = "this session's permission mode is not known to orch yet (it learns it from your first tool call here); adopt it after that"
export const CHECK_GONE = 'the check is gone; ask again'
export const OPEN_TIMEOUT = 'may still be opening; it shows here once it does'
export const ASK_FAILED = 'could not ask for a clash check'

// The verb a press runs, without its `--check`.
export type VerbSpec =
  | { v: 'focus' | 'release'; id: string }
  | { v: 'close'; id: string; force: boolean }
  | { v: 'adopt'; sessionId: string; task: string | null }
  | { v: 'open'; path: string; task: string | null; fresh: boolean }

// The argv (after `orch`) of a verb, with `check` when one is given; null when a value failed its pattern.
export function verbArgv(spec: VerbSpec, me: string, windows: boolean, check: string | null): string[] | null {
  switch (spec.v) {
    case 'focus': return focusArgv(spec.id)
    case 'release': return releaseArgv(spec.id)
    case 'close': return closeArgv(spec.id, { force: spec.force, check })
    case 'adopt': return adoptArgv(spec.sessionId, me, { task: spec.task, check })
    case 'open': return openArgv(spec.path, me, windows, { task: spec.task, fresh: spec.fresh })
  }
}

export type PaPhase = 'running' | 'confirm' | 'waiting' | 'clash' | 'unmanaged'
// The one action in flight. Plain data (it is kept in an atom for the drawing); `checkId` is set once a check was asked.
export type PaAction = {
  rowKey: string // the row its lines appear under: an agent id, a session id, or `add`
  spec: VerbSpec
  route: { repo: string; target: CheckTarget } | null
  phase: PaPhase
  checkId: string | null
  askedRead: number // the number of the last read that began before the check was asked: it does not judge the check
  text: string | null // the question of `confirm` and `unmanaged`
  forceLabel: string // the label of the forced stop's button
  unmanaged: PaUnmanaged[]
}
export type PaResult = { key: string; line: string; tone: 'error' | 'warning' }

// The ids after `has busy agents below it: ` in the CLI's refusal of a plain stop.
export function busyIds(stderr: string): string[] {
  const text = unOrch(stderr.trimStart()).split('\n')[0] ?? ''
  const at = text.indexOf(`${BUSY_BELOW}: `)
  return at < 0 ? [] : text.slice(at + BUSY_BELOW.length + 2).split(',').map(s => s.trim()).filter(isAgentId)
}

// Mockup 8's question: `<child>, opened by it, is still busy and keeps running. Stop <task> anyway?`
export function forceConfirm(task: string, children: string[]): string {
  const names = children.map(c => sanitize(c, 48)).filter(c => c !== '')
  const who = names.length === 0 ? 'An agent it opened' : names.length === 1 ? names[0]! : `${names[0]} and ${names.length - 1} more`
  return `${who}, opened by it, ${names.length > 1 ? 'are still busy and keep' : 'is still busy and keeps'} running. Stop ${sanitize(task, 48)} anyway?`
}

// A check the verb accepts: clear, or overridden (by anyone: C5).
export const checkAccepted = (c: PaCheck) => c.state === 'clear' || c.overriddenAt !== null

// The CLI's answer to an override of a check that turned clear: nothing to override, so the verb goes on.
export const nothingToOverride = (stderr: string, checkId: string) => refusalLine(stderr) === `check ${checkId} is clear: nothing to override`

// What a pending action does with the check list a read just returned (`readAt` is that read's number).
export type Advance = 'none' | 'gone' | 'run' | 'waiting' | 'clash'
export function advance(a: PaAction, checks: PaCheck[] | null, readAt: number): Advance {
  if ((a.phase !== 'waiting' && a.phase !== 'clash') || a.checkId === null || checks === null || readAt <= a.askedRead) return 'none'
  const rec = checks.find(c => c.id === a.checkId)
  if (!rec) return 'gone'
  if (checkAccepted(rec)) return 'run'
  return rec.state === 'clash' ? 'clash' : 'waiting'
}
