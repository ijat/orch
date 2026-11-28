// orch's project-agents mod, the part every session runs (step 3): an 8 s tick that asks `orch project-agents gate --json`
// whether project agents are on here and, only when they are, polls the session's inbox, shows its notices, submits one
// message at a time and serves the two tools `orch_open` and `orch_send`.
//
// The module never runs `ctl`, never passes text to `claude`, writes no orch file of its own and, while the gate reads
// `off`, runs nothing but that one `gate` call per tick. plugin/hooks/register.tsx starts it from the plugin's one
// session.start hook.
import type { EngineInterface, Register } from 'claude-code'

import {
  OPEN_DESCRIPTION, OPEN_SCHEMA, OPEN_TOOL, OPEN_TOOL_FULL, REFUSE_AGENT, REFUSE_LONG_ARGV, SEND_DESCRIPTION, SEND_SCHEMA, SEND_TOOL,
  SEND_TOOL_FULL, argvTooLongOnWindows, earlierNoticesLine, heldLine, noticeLine, openArgv, parseGate, parsePoll, promptText, refusalFor, sendArgv,
  toolResult,
} from './lib'
import type { Gate, Poll } from './lib'

const TICK_MS = 8000 // the pane's poll cadence (POLL_MS in pane/register.tsx)
const RUN_TIMEOUT_MS = 10000
const OPEN_TIMEOUT_MS = 120000
const SEND_TIMEOUT_MS = 30000

// -- state (one mod instance per session; start resets it) ------------------------------------------

let ticking = false
let lastGate: Gate | null = null // the last value the gate verb gave; null before the first good read and after a bad one
let toolsRegistered = false
let turnRunning = false // a main-thread turn runs (turn.start seen, turn.complete not yet)
let submitting = false // the mod's own submit is in flight
// What belongs to one session id (a /clear changes the id): reset when it does.
let sessionId: string | null = null
let noticeMax: number | null = null // the highest notice seq seen; null before the first good poll
const shownHeld = new Set<string>() // `${seq}:${reason}`
const submitted = new Set<number>() // message seqs submitted in this mod's life

function debug($: EngineInterface, text: string) {
  $.ui.log(`orch-project-agents: ${text}`, { to: 'debug' })
}

function resetSession(id: string) {
  sessionId = id
  noticeMax = null
  shownHeld.clear()
  submitted.clear()
}

// `orch` is a Python script; Windows does not honour its #! line, so it runs through `python` there (as the pane does).
async function orchArgv($: EngineInterface, args: readonly string[]): Promise<{ argv: string[]; windows: boolean }> {
  const windows = (await $.env.get('OS')) === 'Windows_NT'
  const orch = `${$.plugin.root.replace(/\\/g, '/')}/bin/orch`
  return { argv: [...(windows ? ['python'] : []), orch, ...args], windows }
}

// -- the tick -------------------------------------------------------------------------------------

async function readGate($: EngineInterface): Promise<Gate | null> {
  try {
    const { argv } = await orchArgv($, ['project-agents', 'gate', '--json'])
    const ran = await $.process.run(argv, { timeoutMs: RUN_TIMEOUT_MS })
    if (ran.exitCode !== 0) return null
    return parseGate(ran.stdout)
  } catch (err) {
    debug($, `gate read failed: ${String(err)}`)
    return null
  }
}

async function readPoll($: EngineInterface, id: string, ack?: number): Promise<Poll | null> {
  try {
    const { argv } = await orchArgv($, ['project-agents', 'poll', `--session=${id}`, ...(ack === undefined ? [] : [`--ack=${ack}`]), '--json'])
    const ran = await $.process.run(argv, { timeoutMs: RUN_TIMEOUT_MS })
    if (ran.exitCode !== 0) {
      debug($, `poll${ack === undefined ? '' : ' --ack'} exit ${ran.exitCode}`)
      return null
    }
    const poll = parsePoll(ran.stdout)
    if (poll === null) debug($, 'poll printed something that is not a poll answer')
    return poll
  } catch (err) {
    debug($, `poll failed: ${String(err)}`)
    return null
  }
}

async function ensureTools($: EngineInterface) {
  if (toolsRegistered) return
  try {
    await $.tool.register({ name: OPEN_TOOL, description: OPEN_DESCRIPTION, inputSchema: OPEN_SCHEMA, isDeferred: false })
    await $.tool.register({ name: SEND_TOOL, description: SEND_DESCRIPTION, inputSchema: SEND_SCHEMA, isDeferred: false })
    toolsRegistered = true
  } catch (err) {
    debug($, `could not register the tools: ${String(err)}`) // tried again on the next tick
  }
}

async function notify($: EngineInterface, text: string) {
  try {
    await $.ui.notify(text)
  } catch (err) {
    debug($, `notify failed: ${String(err)}`)
  }
}

// Each notice above the highest seq seen, once. The first good poll of a session id shows a count instead of the pile.
async function showNotices($: EngineInterface, poll: Poll) {
  const seqs = poll.notices.map(n => n.seq)
  if (seqs.length === 0) {
    if (noticeMax === null) noticeMax = 0
    return
  }
  const top = Math.max(...seqs)
  if (noticeMax === null) {
    noticeMax = top
    await notify($, earlierNoticesLine(poll.notices.length))
    return
  }
  if (top < noticeMax) {
    noticeMax = top // the file was replaced: nothing in it is shown
    return
  }
  const fresh = poll.notices.filter(n => n.seq > noticeMax!).sort((a, b) => a.seq - b.seq)
  noticeMax = top
  for (const n of fresh) await notify($, noticeLine(n))
}

async function showHeld($: EngineInterface, poll: Poll) {
  for (const h of poll.held) {
    const key = `${h.seq}:${h.reason}`
    if (shownHeld.has(key)) continue
    shownHeld.add(key)
    await notify($, heldLine(h)) // shown to the user only: never submitted, never given to the model
  }
}

async function ack($: EngineInterface, id: string, seq: number) {
  const done = await readPoll($, id, seq)
  if (done === null) debug($, `ack of message ${seq} failed; it is retried on the next tick`)
}

// A rejected submit (a throw, or a `drop` answer) is not acked: the message comes again.
async function submit($: EngineInterface, text: string): Promise<boolean> {
  try {
    const result = await $.prompt.submit({ text })
    return !(result && typeof result === 'object' && 'drop' in result && result.drop !== undefined)
  } catch (err) {
    debug($, `submit rejected: ${String(err)}`)
    return false
  }
}

async function deliver($: EngineInterface, id: string, poll: Poll) {
  const m = poll.message
  if (m === null) return
  if (submitted.has(m.seq)) {
    await ack($, id, m.seq) // submitted already: only its ack is retried
    return
  }
  if (turnRunning || submitting) return // it comes again on a later tick
  submitting = true
  try {
    if (!(await submit($, promptText(m)))) return
    submitted.add(m.seq)
  } finally {
    submitting = false
  }
  await ack($, id, m.seq)
}

async function tick($: EngineInterface) {
  if (ticking) return
  ticking = true
  try {
    lastGate = await readGate($)
    if (lastGate === null || !lastGate.on) return
    await ensureTools($)
    const id = await $.session.id()
    if (typeof id !== 'string' || !id) return
    if (id !== sessionId) resetSession(id)
    const poll = await readPoll($, id)
    if (poll === null) return
    await showNotices($, poll)
    await showHeld($, poll)
    await deliver($, id, poll)
  } catch (err) {
    debug($, `tick failed: ${String(err)}`)
  } finally {
    ticking = false
  }
}

// -- the tools ------------------------------------------------------------------------------------

type Served = { result: string } | { deny: string }

async function serve($: EngineInterface, e: Record<string, unknown>, which: 'open' | 'send'): Promise<Served> {
  if (e.agentId !== undefined) return { deny: REFUSE_AGENT }
  if (lastGate === null || !lastGate.on) return { deny: refusalFor(lastGate) }
  const id = await $.session.id()
  const checked = which === 'open' ? openArgv(e, id) : sendArgv(e, id)
  if (!checked.ok) return { deny: checked.reason }
  const { argv, windows } = await orchArgv($, checked.argv)
  if (windows && argvTooLongOnWindows(argv)) return { deny: REFUSE_LONG_ARGV }
  try {
    const ran = await $.process.run(argv, { timeoutMs: which === 'open' ? OPEN_TIMEOUT_MS : SEND_TIMEOUT_MS })
    return { result: toolResult(ran.exitCode, ran.stdout, ran.stderr) }
  } catch (err) {
    return { deny: `orch did not finish (${String(err)}); check \`orch project-agents status\` before trying again` }
  }
}

// -- registration ---------------------------------------------------------------------------------

// The mod's session-start work. plugin/hooks/register.tsx runs it from the plugin's one session.start hook, in its own
// try/catch. The tools are registered by the first tick that finds project agents on, not here.
export async function startProjectAgents($: EngineInterface): Promise<void> {
  ticking = false
  lastGate = null
  toolsRegistered = false
  turnRunning = false
  submitting = false
  sessionId = null
  noticeMax = null
  shownHeld.clear()
  submitted.clear()
  $.clock.every(TICK_MS, () => void tick($))
}

// The main loop's turn state. An unmatched `turn.start` / `turn.complete` hook may be registered once per module, and the
// ui mod (turn.start, format-view.tsx) and the pane (turn.complete, pane/register.tsx) hold those: each calls one of
// these as its handler's first act. A subagent's turn carries `agentId` and does not count.
export function noteTurnStart() {
  turnRunning = true
}

export function noteTurnEnd() {
  turnRunning = false
}

export const registerProjectAgents: Register = on => {
  // The tools run at `tool.run`, once the permission check (orch's hook, then auto mode) has allowed the call; a
  // `tool.call` handler would answer ahead of that check.
  on('tool.run', { tool: OPEN_TOOL_FULL }, ($, e) => serve($, e as unknown as Record<string, unknown>, 'open'))
  on('tool.run', { tool: SEND_TOOL_FULL }, ($, e) => serve($, e as unknown as Record<string, unknown>, 'send'))
}
