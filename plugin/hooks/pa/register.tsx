// orch's project-agents mod, the part every session runs (step 3): an 8 s tick that asks `orch project-agents gate --json`
// whether project agents are on here and, only when they are, polls the session's inbox, shows its notices, submits one
// message at a time and serves the two tools `orch_open` and `orch_send`.
//
// A session whose own record the poll names (`self`, a project agent) also reports its state, confirms an adoption,
// gets orch's role text once when adopted, compacts once per idle period and closes itself when idle long enough (step 4).
// A fresh agent with a first task is handed it after a start-up check that makes its permission mode known: the mod's
// own listener of the engine's UserPromptSubmit event passes that mode to `orch hook mode`, then `take-task` runs (step 5).
//
// Another session's text (an inbox message, a first task) reaches the model only after the engine's own UserPromptSubmit event
// for that very prompt has been checked against orch's class rule on the mode it reports (S1); the start-up check and the role
// text carry no other session's text and are not checked.
//
// The module never runs `ctl`, never passes text to `claude`, writes no orch file of its own and, while the gate reads
// `off`, runs nothing but that one `gate` call per tick. plugin/hooks/register.tsx starts it from the plugin's one
// session.start hook.
import type { EngineInterface, Register } from 'claude-code'

import {
  COMPACT_AFTER_MS, COMPACT_MIN_TOKENS, IDLE_MIN_FLOOR, PRIMER, ROLE_PATH, askText, taskPrompt, closeBlocker, parseIdleMin, permissionText, roleKey, rolePrompt,
  OPEN_DESCRIPTION, OPEN_SCHEMA, OPEN_TOOL, OPEN_TOOL_FULL, REFUSE_AGENT, REFUSE_LONG_ARGV, SEND_DESCRIPTION, SEND_SCHEMA, SEND_TOOL,
  SEND_TOOL_FULL, argvTooLongOnWindows, earlierNoticesLine, heldLine, messageId, noticeLine, openArgv, parseGate, parsePoll, parseTask, promptText, refusalFor, sendArgv,
  toolResult, DOUBT_TRIES, NO_TRIES, PRIMER_STOPPED, ROLE_STOPPED, afterRefusal, refusalOf, undeliveredLine, undeliveredTaskLine,
} from './lib'
import type { Gate, Live, Owner, Poll, Self, Tries, Verdict } from './lib'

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
const shownHeld = new Set<string>() // `${messageId}:${reason}`
const submitted = new Set<string>() // identities (messageId) of the messages this mod submitted, in its life (D16: never a bare seq)
const refused = new Map<string, Tries>() // identities of the messages whose submit did not enter, and what that counts toward (F5)

// The managed session (step 4). `managed` is the last good poll's `self`: undefined before the first good poll of a
// session id, null for a session that is no project agent.
let managed: Self | null | undefined = undefined
let early: { state: string[] | null; userInput: boolean } = { state: null, userInput: false } // events before it was known
const reports: { sid: string; args: string[] }[] = [] // one at a time, in event order
let draining = false
let askOpen = false // an AskUserQuestion call of the main thread is unanswered
let permTool: string | null = null // a permission dialog is open for this tool
let idleSince: number | null = null // the idle period's start: the last main-thread turn.complete, or later (newIdlePeriod)
let measuredId: string | null = null // the record id the idle clock belongs to (D17); null while the session is no managed agent
let turnGen = 0
let periodCompacted = false // the compaction of this idle period was tried
let closeTried = false // a self-close of this idle period was tried
let closing = false // `close --self` exited 0 or is running: the session is ending
let backgroundWork = false // the last main-thread Stop showed in-flight background tasks or session crons (D10): no idle compaction or close
// D21: the idle report of a turn carries the flag of that turn's Stop, in either event order. `stopSeen`: a main-thread Stop came
// since the last turn start. `idleWaiting`: the turn ended first and its idle report waits for the Stop, or one tick (no Stop
// comes after an aborted turn). While it waits the record still reads `working`, which errs toward busy.
let stopSeen = false
let idleWaiting = false
let idleWaitSince: number | null = null
let confirmTries = 0
let liveStep: Live | null = null // the model and effort of this session's own latest main-loop request (D12); null before the first
let role: 'todo' | 'done' | 'skip' = 'todo' // the role text of an adopted agent, in this mod's life
let roleTries: Tries = NO_TRIES // its refused submits: the DOUBT_TRIES-th one skips it (F6)

// The first-task handshake (step 5).
type ModeRun = { sid: string; mode: string; done?: (written: boolean) => void } // `done`: a delivery check waits on its own run
const modeQueue: ModeRun[] = [] // `orch hook mode` runs, one at a time, in event order
let modeRunning: ModeRun | null = null
let modeDraining = false
let modeWritten: ModeRun | null = null // the last mode a run wrote with exit 0 (per session id)
let primerSent = false // the primer was submitted in this mod's life
let primerTries: Tries = NO_TRIES // its refused submits: the DOUBT_TRIES-th one stops it for the mod's life (F6)
let primerWait = false // the primer's turn has not ended
let primerTurnSeen = false
let primerTicks = 0 // ticks spent waiting for a primer whose turn never started
let nullTaken = false // take-task ran once with the class still unknown (so the roots get the held notice)
// A printed task whose submit has not resolved; `tries`: its refused submits (F5).
let pendingTask: { text: string; owner: Owner | null; cls: 'prompting' | 'bypassing'; tries: Tries } | null = null
// The prompt of another session's text that the mod is submitting now (S1): while it is set, every main-thread
// UserPromptSubmit event is that prompt's check, made on the mode the engine reports for it. `seq` for an inbox message,
// `cls` for a first task. What the checks found stays on it for the submit's caller (F5): `verdict`, the first check of an
// event with exactly this text; `rewritten`, an event with other text was checked meanwhile.
type Delivering = { text: string; seq: number | null; id: string | null; cls: 'prompting' | 'bypassing' | null; verdict?: Verdict; rewritten: boolean }
let delivering: Delivering | null = null
let checking = 0 // delivery checks begun and not yet settled (one the engine gave up on still counts until it settles)

function debug($: EngineInterface, text: string) {
  $.ui.log(`orch-project-agents: ${text}`, { to: 'debug' })
}

function resetSession(id: string) {
  sessionId = id
  measuredId = null
  noticeMax = null
  shownHeld.clear()
  submitted.clear()
  refused.clear() // identities of one session id's inbox
  managed = undefined // events from here to the new id's first good poll are remembered (`early`) for it
  periodCompacted = false
  closeTried = false
  confirmTries = 0
  role = 'todo'
  roleTries = NO_TRIES
  nullTaken = false
  pendingTask = null
  delivering = null
  primerWait = false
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
    const key = `${messageId(h)}:${h.reason}`
    if (shownHeld.has(key)) continue
    shownHeld.add(key)
    await notify($, heldLine(h)) // shown to the user only: never submitted, never given to the model
  }
}

async function ack($: EngineInterface, id: string, seq: number) {
  const done = await readPoll($, id, seq)
  if (done === null) debug($, `ack of message ${seq} failed; it is retried on the next tick`)
}

// A new idle period (D17): it starts now, or not at all while a turn runs (that turn's end starts it). Both idle acts, the
// compaction and the self-close, count from it, and each gets its one try in it again. The inputs: a turn end (noteTurnEnd),
// the session becoming managed under a record id (tick), and every submit of this mod that entered.
async function newIdlePeriod($: EngineInterface) {
  const gen = turnGen
  periodCompacted = false
  closeTried = false
  if (turnRunning) {
    idleSince = null
    return
  }
  const now = await $.clock.now()
  if (gen === turnGen && !turnRunning) idleSince = now // a turn event meanwhile has decided it already
}

// A rejected submit (a throw, or a `drop` answer) is not acked: the message comes again. One that entered starts a new idle
// period: its turn.start may come later, and until it does the session is not idle from before the submit.
async function submit($: EngineInterface, text: string): Promise<boolean> {
  let entered: boolean
  try {
    const result = await $.prompt.submit({ text })
    entered = !(result && typeof result === 'object' && 'drop' in result && result.drop !== undefined)
  } catch (err) {
    debug($, `submit rejected: ${String(err)}`)
    return false
  }
  if (entered) {
    try {
      await newIdlePeriod($)
    } catch (err) {
      debug($, `idle period not restarted: ${String(err)}`) // the submit entered all the same
    }
  }
  return entered
}

async function deliver($: EngineInterface, id: string, poll: Poll) {
  const m = poll.message
  if (m === null) return
  const ident = messageId(m)
  if (submitted.has(ident)) {
    await ack($, id, m.seq) // this very message was submitted already: only its ack is retried
    return
  }
  const before = refused.get(ident) ?? NO_TRIES
  if (before.stopped) return // not submitted again in this mod's life (F5): it stays queued and unacked
  if (turnRunning || submitting) return // it comes again on a later tick
  submitting = true
  const d: Delivering = { text: promptText(m), seq: m.seq, id: ident, cls: null, rewritten: false }
  delivering = d
  let sent = false
  try {
    sent = await submit($, d.text)
    if (sent) submitted.add(ident)
  } finally {
    delivering = null
    submitting = false
  }
  if (!sent) {
    refused.set(ident, await noteRefused($, d, before, why => undeliveredLine(m.seq, m.fromName, why, poll.self !== null)))
    return
  }
  refused.delete(ident)
  await ack($, id, m.seq)
}

// A submit of another session's text did not enter: what its checks found decides what that counts toward (lib.ts,
// afterRefusal); once it is not to be submitted again in this mod's life, the user is told once (F5).
async function noteRefused($: EngineInterface, d: Delivering, before: Tries, line: (why: 'rewritten' | 'doubt') => string): Promise<Tries> {
  const why = refusalOf(d.verdict, d.rewritten)
  const after = afterRefusal(before, why)
  if (after.stopped && !before.stopped && why !== 'held') {
    debug($, `${d.seq === null ? 'the first task' : `message ${d.seq}`} is not submitted again in this mod's life (${why})`)
    await notify($, line(why))
  }
  return after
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
    const known = managed !== undefined
    managed = poll.self
    if (!known) flushEarly($, id)
    if (closing) return
    if (idleWaiting) { // the Stop of an ended turn did not come: send the idle report with the last flag after one tick
      const now = await $.clock.now()
      if (idleWaitSince === null) idleWaitSince = now
      else if (now - idleWaitSince >= TICK_MS) sendIdle($)
    }
    const self = poll.self
    if (self === null) measuredId = null
    else if (self.state !== 'adopting' && self.id !== measuredId) { // became managed, or under a new record id: its idle time counts from now
      measuredId = self.id
      await newIdlePeriod($)
    }
    let step: Step = 'go'
    if (self !== null) {
      if (self.state === 'adopting') {
        await confirmAdoption($, id)
        return
      }
      if (self.origin === 'adopted' && !(await roleTextDone($, id, self))) return
      step = await handshake($, id, self)
      if (step === 'wait') return
    }
    if (step === 'go') await deliver($, id, poll)
    // A stopped item keeps the inbox waiting but not the idle work (F7): compaction goes on, and closeBlocker still refuses
    // the close while the poll hands a message or a task waits on disk (step 4's conditions).
    const stopped = poll.message !== null && refused.get(messageId(poll.message))?.stopped === true
    if (self !== null && (step === 'stuck' || poll.message === null || stopped)) await idleWork($, self, poll)
  } catch (err) {
    debug($, `tick failed: ${String(err)}`)
  } finally {
    ticking = false
  }
}

// -- the managed session: reports ------------------------------------------------------------------

const gateOn = () => lastGate !== null && lastGate.on

const backgroundArg = () => (backgroundWork ? '--background=on' : '--background=off')

// The idle report of a turn, with its Stop's flag (D21). Nothing while the session is closing.
function sendIdle($: EngineInterface) {
  idleWaiting = false
  idleWaitSince = null
  if (!closing) report($, ['--state=idle', backgroundArg()])
}

// Queue one `report` for this session. Nothing while the gate reads off or for a session that is no project agent;
// before the first good poll the last state and a user input are remembered and sent once `self` is known.
function report($: EngineInterface, args: string[]) {
  if (lastGate !== null && !lastGate.on) return
  if (managed === undefined) {
    if (args[0] === '--user-input') early.userInput = true
    else early.state = args
    return
  }
  if (managed === null || sessionId === null) return
  reports.push({ sid: sessionId, args })
  void drain($)
}

function flushEarly($: EngineInterface, id: string) {
  const { state, userInput } = early
  early = { state: null, userInput: false }
  if (managed === null || managed === undefined) return
  if (userInput) reports.push({ sid: id, args: ['--user-input'] })
  if (state !== null) reports.push({ sid: id, args: state })
  void drain($)
}

async function runOrch($: EngineInterface, args: string[], what: string): Promise<{ exitCode: number; stdout: string; stderr: string } | null> {
  try {
    const { argv } = await orchArgv($, args)
    const ran = await $.process.run(argv, { timeoutMs: RUN_TIMEOUT_MS })
    if (ran.exitCode !== 0) debug($, `${what} exit ${ran.exitCode}`)
    return ran
  } catch (err) {
    debug($, `${what} failed: ${String(err)}`)
    return null
  }
}

// One report at a time, so a slow one cannot land after the next. A failed one is logged and not retried.
async function drain($: EngineInterface) {
  if (draining) return
  draining = true
  try {
    while (reports.length) {
      const r = reports.shift()!
      if (!gateOn()) continue
      await runOrch($, ['project-agents', 'report', `--session=${r.sid}`, ...r.args], `report ${r.args[0]}`)
    }
  } finally {
    draining = false
  }
}

// The session's end: always `closed`, a `close --self` in flight included. That close holds the registry lock across
// the tab close and its own record write, so this report waits on the lock, lands after it and changes nothing then.
async function endReport($: EngineInterface, sid: string) {
  if (!gateOn() || managed === null || managed === undefined || sid !== sessionId) return
  reports.length = 0 // reports not yet started would only be refused by a closed record
  await runOrch($, ['project-agents', 'report', `--session=${sid}`, '--state=closed', '--reason=user'], 'end report')
}

const questionOpen = () => askOpen || permTool !== null

// -- the first task (step 5) -----------------------------------------------------------------------

const modesBusy = () => modeQueue.length > 0 || modeRunning !== null

// The mode the engine reported for this session's own main thread, handed to orch's one writer (`orch hook mode`, which is
// note_mode: the only validation). One run at a time, in event order; a failed run is a debug line and no retry.
async function drainModes($: EngineInterface) {
  if (modeDraining) return
  modeDraining = true
  try {
    while (modeQueue.length) {
      const m = modeQueue.shift()!
      if (!gateOn()) {
        m.done?.(false)
        continue
      }
      modeRunning = m
      let written = false
      try {
        const { argv } = await orchArgv($, ['hook', 'mode'])
        const ran = await $.process.run(argv, { stdin: JSON.stringify({ session_id: m.sid, permission_mode: m.mode }), timeoutMs: RUN_TIMEOUT_MS })
        if (ran.exitCode === 0) {
          modeWritten = { sid: m.sid, mode: m.mode }
          written = true
        } else debug($, `hook mode exit ${ran.exitCode}`)
      } catch (err) {
        debug($, `hook mode failed: ${String(err)}`)
      } finally {
        modeRunning = null
        m.done?.(written)
      }
    }
  } finally {
    modeDraining = false
  }
}

// The listener's work: queue a mode run when this session's main thread reported a mode that differs from the last one
// written. The value of `agent_id` is tested, never the key's presence (probe P18c).
async function noteMode($: EngineInterface, e: Record<string, unknown>) {
  if (e.agent_id !== undefined || !gateOn()) return
  const sid = e.session_id
  const mode = e.permission_mode
  if (typeof sid !== 'string' || typeof mode !== 'string') return
  if ((await $.session.id()) !== sid) return
  const last = modeQueue.length ? modeQueue[modeQueue.length - 1]! : modeRunning ?? modeWritten
  if (last !== null && last.sid === sid && last.mode === mode) return
  modeQueue.push({ sid, mode })
  void drainModes($)
}

// The mode this prompt's own UserPromptSubmit event reports is what counts (S1): a Shift-Tab fires no event, so the class
// orch has on file can be stale. While the mod submits a prompt with another session's text, every main-thread
// UserPromptSubmit is checked: its text must be exactly the submitted one (a prompt another plugin rewrote, or the engine
// changed, is not the one the mod judged), the listener writes the reported mode through `orch hook mode` (waiting for it),
// asks `poll` again and lets the prompt in only if that poll read this very mode from the file (so the write landed and the
// judgement was made on it) and still hands out this message (or, for a first task, the session's class now equals the
// opener's stamp). Anything else blocks the prompt: a mismatch, a failure, a throw, and an overrun of the hook's budget
// (the registration's `.catch`). The engine then answers the submit with a drop, the message stays queued and a task stays
// in memory. What the checks found decides whether it is submitted again (F5, noteRefused): a prompt orch holds on the
// reported mode, once it fits; one Claude Code received with other text, not in this mod's life; one with no verdict, at
// most DOUBT_TRIES times in all.
const NOT_DELIVERED = "orch: a message from another session was not delivered: orch could not show that it fits this session's permission mode now; it stays queued"

// `other`: the event is not the submitted prompt (its text differs); blocked like any answer but `pass`.
async function deliveryVerdict($: EngineInterface, e: Record<string, unknown>, d: Delivering): Promise<Verdict | 'other'> {
  if (e.prompt !== d.text) {
    debug($, 'a prompt while another session\'s text was being submitted is not that text: blocked')
    await noteMode($, e) // the reported mode still reaches orch's file (noteMode checks the payload itself)
    return 'other'
  }
  if (e.agent_id !== undefined || typeof e.session_id !== 'string' || typeof e.permission_mode !== 'string' || !gateOn()) return 'doubt'
  const id = await $.session.id()
  if (id !== e.session_id) return 'doubt'
  const written = await new Promise<boolean>(resolve => {
    modeQueue.push({ sid: id, mode: e.permission_mode as string, done: resolve })
    void drainModes($)
  })
  if (!written) return 'doubt'
  const poll = await readPoll($, id)
  if (poll === null) return 'doubt'
  const handed = d.seq !== null
    ? poll.message !== null && messageId(poll.message) === d.id
    : poll.self !== null && poll.self.class !== null && poll.self.class === d.cls
  if (!handed) return 'held' // the next tick's poll reads this same file, so it holds it too
  return poll.mode === e.permission_mode ? 'pass' : 'doubt' // exit 0 alone does not show the write landed
}

// The first check of an event with exactly the prompt's text settles its verdict, so a check that settles after the engine
// gave up on it (the `.catch` answered `doubt`) changes nothing; an event with other text marks it `rewritten`.
function noteVerdict(d: Delivering, verdict: Verdict | 'other') {
  if (verdict === 'other') d.rewritten = true
  else if (d.verdict === undefined) d.verdict = verdict
}

// Hand a printed task to the model, with its header. A rejected submit keeps it in memory for the next idle tick, unless
// what its check found stops it for this mod's life (F5). A tick whose poll shows a class other than the opener's stamp
// leaves it there without a submit (the event check is the guard).
async function submitTask($: EngineInterface, self: Self): Promise<boolean> {
  const t = pendingTask
  if (t === null || t.tries.stopped || turnRunning || submitting) return false
  if (self.class !== t.cls) {
    debug($, 'a first task waits: this session is not of its opener\'s permission class now')
    return false
  }
  submitting = true
  const d: Delivering = { text: taskPrompt(t.owner, t.text), seq: null, id: null, cls: t.cls, rewritten: false }
  delivering = d
  let sent = false
  try {
    sent = await submit($, d.text)
    if (sent) pendingTask = null
  } finally {
    delivering = null
    submitting = false
  }
  if (!sent) t.tries = await noteRefused($, d, t.tries, undeliveredTaskLine)
  return sent
}

async function takeTask($: EngineInterface, id: string, self: Self): Promise<boolean> {
  const ran = await runOrch($, ['project-agents', 'take-task', `--session=${id}`, '--json'], 'take-task')
  if (ran === null || ran.exitCode !== 0 || !ran.stdout.trim()) return false // nothing printed: held, or none
  const task = parseTask(ran.stdout)
  if (task === null) {
    debug($, 'take-task printed something that is not a task')
    return false
  }
  // The reply goes to the opener of this very task: a reopened agent's first owner may be a session that ended long ago.
  pendingTask = { text: task.text, owner: task.from ?? self.owners[0] ?? null, cls: task.cls, tries: NO_TRIES }
  await submitTask($, self)
  return true
}

async function sendPrimer($: EngineInterface) {
  primerWait = true // before the submit: the turn may start before it resolves
  primerTurnSeen = false
  primerTicks = 0
  submitting = true
  let sent = false
  try {
    sent = await submit($, PRIMER)
  } finally {
    submitting = false
  }
  if (sent) {
    primerSent = true
    return
  }
  primerWait = false
  primerTries = afterRefusal(primerTries, 'doubt') // not checked, so a refusal has no verdict (F6)
  if (primerTries.stopped) {
    debug($, `the start-up check was refused ${DOUBT_TRIES} times; it is not submitted again in this mod's life`)
    await notify($, PRIMER_STOPPED)
  }
}

// What this tick may do after the handshake: `go`, the inbox goes on; `wait`, nothing more this tick (a submit or a turn of
// the handshake is in flight or due); `stuck`, the inbox waits behind a first task that no submit of this mod's life will
// hand over (held with the class unknown after the start-up check, or stopped), but the idle work goes on (F7).
type Step = 'go' | 'wait' | 'stuck'

// A fresh agent with a first task: the primer first (its turn makes the mode known), then `take-task` on each tick while
// the class is known; nothing from the inbox before the task.
async function handshake($: EngineInterface, id: string, self: Self): Promise<Step> {
  if (pendingTask !== null) {
    if (pendingTask.tries.stopped) return 'stuck'
    await submitTask($, self)
    return 'wait'
  }
  if (primerWait) {
    if (!primerTurnSeen && ++primerTicks > 8) primerWait = false // the primer never started a turn: stop waiting
    return 'wait'
  }
  if (!self.task) {
    // a fresh agent with no task has nothing to wait for
    if (self.state === 'starting' && reports.length === 0 && !draining) report($, ['--state=idle'])
    return 'go'
  }
  if (turnRunning || submitting || modesBusy()) return 'wait'
  if (self.class === null) {
    const primerOver = primerSent || primerTries.stopped
    if (!primerOver && self.state === 'starting' && gateOn()) await sendPrimer($)
    else if (primerOver && !nullTaken) {
      nullTaken = true
      await takeTask($, id, self) // still unknown: held, and each root hears of it
    } else if (nullTaken) return 'stuck' // until the class is known: a prompt of the user's own reports it
    return 'wait'
  }
  return (await takeTask($, id, self)) ? 'wait' : 'go'
}

// -- the managed session: adoption, role text, idle -------------------------------------------------

async function confirmAdoption($: EngineInterface, id: string) {
  if (confirmTries >= 3) return
  confirmTries++
  const ran = await runOrch($, ['project-agents', 'adopt', '--confirm', `--session=${id}`], 'adopt --confirm')
  if ((ran === null || ran.exitCode !== 0) && confirmTries >= 3) {
    debug($, 'the adoption was not confirmed after 3 tries; the record shows stalled and the user may release it')
  }
}

// True once the role text of an adopted agent is in, or cannot be read; false while it still waits (then nothing else
// is submitted this tick). The text is submitted once per session id ($.store remembers it across mod starts).
async function roleTextDone($: EngineInterface, id: string, self: Self): Promise<boolean> {
  if (role !== 'todo') return true
  try {
    if ((await $.store.get(roleKey(id))) !== undefined) {
      role = 'done'
      return true
    }
  } catch (err) {
    debug($, `store read failed: ${String(err)}`) // then the mod's own memory keeps it to one submit
  }
  if (turnRunning || submitting) return false
  let text: unknown
  try {
    text = await $.fs.read(`${$.plugin.root.replace(/\\/g, '/')}/${ROLE_PATH}`)
  } catch (err) {
    text = null
    debug($, `role text unreadable: ${String(err)}`)
  }
  if (typeof text !== 'string' || !text.trim()) {
    role = 'skip' // guidance, not a gate: inbox delivery goes on
    return true
  }
  submitting = true
  let sent = false
  try {
    sent = await submit($, rolePrompt(self.id, text))
  } finally {
    submitting = false
  }
  if (!sent) {
    roleTries = afterRefusal(roleTries, 'doubt') // not checked, so a refusal has no verdict (F6)
    if (!roleTries.stopped) return false
    role = 'skip' // guidance, not a gate: the inbox goes on, as for an unreadable file
    debug($, `the role text was refused ${DOUBT_TRIES} times; it is skipped in this mod's life`)
    await notify($, ROLE_STOPPED)
    return false // the inbox goes on from the next tick
  }
  role = 'done'
  try {
    await $.store.set(roleKey(id), true)
  } catch (err) {
    debug($, `store write failed: ${String(err)}`)
  }
  return false // the role text is this tick's one submit
}

// Once per idle period: the self-close when its conditions hold (read on this tick), else the compaction (D8).
async function idleWork($: EngineInterface, self: Self, poll: Poll) {
  const blocker = () => closeBlocker({ idle: idleSince !== null, turnRunning, backgroundWork, questionOpen: questionOpen(), submitting, message: poll.message !== null, taskWaiting: self.task || (pendingTask !== null && !pendingTask.tries.stopped), self })
  if (idleSince === null || turnRunning) return
  const idle = (await $.clock.now()) - idleSince
  if (!closeTried && idle >= IDLE_MIN_FLOOR * 60_000 && blocker() === null) {
    const ran = await runOrch($, ['setting', 'get', 'project_agent_idle_min'], 'setting get project_agent_idle_min')
    const min = ran !== null && ran.exitCode === 0 ? parseIdleMin(ran.stdout) : null
    // the setting read took time: the conditions are read again before the act
    if (min !== null && idleSince !== null && (await $.clock.now()) - idleSince >= min * 60_000 && blocker() === null) {
      closeTried = true
      closing = true
      const closed = await runOrch($, ['project-agents', 'close', self.id, '--self'], 'close --self')
      if (closed === null || closed.exitCode !== 0) closing = false // no new try before a later idle period
      return
    }
  }
  if (periodCompacted || idle < COMPACT_AFTER_MS || self.busy || questionOpen() || submitting || backgroundWork) return
  periodCompacted = true
  let tokens: unknown
  try {
    tokens = (await $.session.usage()).context.tokens
  } catch (err) {
    debug($, `usage read failed: ${String(err)}`)
    return
  }
  if (typeof tokens !== 'number' || tokens < COMPACT_MIN_TOKENS || turnRunning || submitting) return
  try {
    const r = await $.session.compact({})
    if (r.skip === undefined) report($, ['--compacted'])
    else debug($, `compaction skipped: ${r.skip}`)
  } catch (err) {
    debug($, `compaction failed: ${String(err)}`) // not retried in this period
  }
}

// -- the tools ------------------------------------------------------------------------------------

type Served = { result: string } | { deny: string }

// What a new agent runs on when the call names no model or effort (D12): this session's latest main-loop request; before
// the first one, the session's model and no effort.
async function liveChoice($: EngineInterface): Promise<Live> {
  if (liveStep !== null) return liveStep
  try {
    const model = await $.session.model()
    return typeof model === 'string' ? { model } : {}
  } catch (err) {
    debug($, `model read failed: ${String(err)}`)
    return {}
  }
}

async function serve($: EngineInterface, e: Record<string, unknown>, which: 'open' | 'send'): Promise<Served> {
  if (e.agentId !== undefined) return { deny: REFUSE_AGENT }
  if (lastGate === null || !lastGate.on) return { deny: refusalFor(lastGate) }
  const id = await $.session.id()
  const checked = which === 'open' ? openArgv(e, id, await liveChoice($)) : sendArgv(e, id)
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
  measuredId = null
  noticeMax = null
  shownHeld.clear()
  submitted.clear()
  refused.clear()
  managed = undefined
  early = { state: null, userInput: false }
  reports.length = 0
  draining = false
  askOpen = false
  permTool = null
  idleSince = null
  periodCompacted = false
  closeTried = false
  closing = false
  backgroundWork = false
  stopSeen = false
  idleWaiting = false
  idleWaitSince = null
  liveStep = null
  confirmTries = 0
  role = 'todo'
  roleTries = NO_TRIES
  modeQueue.length = 0
  modeRunning = null
  modeDraining = false
  modeWritten = null
  primerSent = false
  primerTries = NO_TRIES
  primerWait = false
  primerTurnSeen = false
  primerTicks = 0
  nullTaken = false
  pendingTask = null
  delivering = null
  $.clock.every(TICK_MS, () => void tick($))
}

// The main loop's turn state. An unmatched `turn.start` / `turn.complete` hook may be registered once per module, and the
// ui mod (turn.start, format-view.tsx) and the pane (turn.complete, pane/register.tsx) hold those: each calls one of
// these as its handler's first act. A subagent's turn carries `agentId` and does not count. A turn start ends the idle
// period; a turn end starts the next one.
export function noteTurnStart($: EngineInterface) {
  turnRunning = true
  if (primerWait) primerTurnSeen = true
  turnGen++
  idleSince = null
  periodCompacted = false
  closeTried = false
  stopSeen = false
  idleWaiting = false
  idleWaitSince = null
  report($, ['--state=working'])
}

export function noteTurnEnd($: EngineInterface) {
  turnRunning = false
  if (primerWait && primerTurnSeen) primerWait = false // the start-up check is answered
  askOpen = false
  permTool = null
  const gen = ++turnGen
  if (stopSeen) sendIdle($)
  else idleWaiting = true // its Stop comes next, or the tick sends the report (D21)
  void $.clock.now().then(now => {
    if (gen === turnGen && !turnRunning) {
      idleSince = now
      if (idleWaiting && idleWaitSince === null) idleWaitSince = now
    }
  }, () => undefined)
}

// A main-thread tool call of the tool whose permission dialog is open has ended: back to working.
function permissionEnded($: EngineInterface, e: Record<string, unknown>) {
  if (e.agent_id !== undefined || permTool === null || permTool !== e.tool_name) return
  permTool = null
  report($, ['--state=working'])
}

export const registerProjectAgents: Register = on => {
  // A prompt the user typed at the terminal: the record's `user_input_at` (a plugin's or a peer's prompt is none).
  on('prompt.submit', async ($, e, next) => {
    if (e.origin?.kind === 'composer') report($, ['--user-input'])
    return next(e)
  })

  // A question to the user: AskUserQuestion's whole call. Matched to that one tool: a `tool.call` hook that may match a tool
  // turns off, for that tool, what carries its output past the hook (the move to the background, live output), so an
  // unmatched one would take that from every tool of every session (types: tool.run remarks, 2.1.332).
  on('tool.call', { tool: 'AskUserQuestion' }, async ($, e, next) => {
    if (e.agentId !== undefined) return next(e)
    askOpen = true
    report($, ['--state=question', '--question=ask', `--text=${askText((e as unknown as Record<string, unknown>).questions)}`])
    try {
      return await next(e)
    } finally {
      askOpen = false
      report($, ['--state=working'])
    }
  })

  // Main-thread inputs carry the `agent_id` key with the value undefined (probe P18c): the value is tested, not the key.
  on('classic.PermissionRequest', async ($, e, next) => {
    if (e.agent_id === undefined) {
      permTool = typeof e.tool_name === 'string' ? e.tool_name : ''
      report($, ['--state=question', '--question=permission', `--text=${permissionText(e.tool_name, e.tool_input)}`])
    }
    return next(e)
  })

  // A permission dialog ends with its tool call: the call ran (PostToolUse), failed (PostToolUseFailure) or was refused
  // (PermissionDenied). Classic listeners, after the call: nothing holds the tool's own output. The turn's end clears it too.
  on('classic.PostToolUse', async ($, e, next) => {
    permissionEnded($, e as unknown as Record<string, unknown>)
    return next(e)
  })
  on('classic.PostToolUseFailure', async ($, e, next) => {
    permissionEnded($, e as unknown as Record<string, unknown>)
    return next(e)
  })
  on('classic.PermissionDenied', async ($, e, next) => {
    permissionEnded($, e as unknown as Record<string, unknown>)
    return next(e)
  })

  // The model and effort this session's main loop asks for (D12): kept to give a new project agent the same. A pass-through
  // hook: the stream, the result and the event are `next`'s, nothing is rewritten. A subagent's step carries its `agentId`
  // and is not this session's choice.
  on('turn.step', async function* ($, e, next) {
    if (e.agentId === undefined) liveStep = { model: e.model, effort: typeof e.effort === 'string' ? e.effort : undefined }
    return yield* next(e)
  })

  // The session's own background work (D10): a main-thread Stop says whether tasks or crons are in flight that will wake it
  // later. While any are, the session is paused, not done, and the idle work (compaction, `close --self`) waits. A field the
  // event lacks counts as empty. Observe only: the event's result is `next(e)`'s.
  on('classic.Stop', async ($, e, next) => {
    const event = e as unknown as Record<string, unknown>
    if (event.agent_id === undefined) {
      const n = (v: unknown) => (Array.isArray(v) ? v.length : 0)
      backgroundWork = n(event.background_tasks) + n(event.session_crons) > 0
      stopSeen = true
      if (idleWaiting) sendIdle($) // the turn ended first: its idle report goes with this flag
      else if (managed !== undefined && !closing) report($, [backgroundArg()]) // before the turn end, or after a report that went without it
    }
    return next(e)
  })

  // The mode the engine reports for this session's own main thread, the handshake's one source (step 5). It queues the run
  // and lets the prompt through at once; nothing of the prompt is read.
  // While the mod itself submits a prompt carrying another session's text, every main-thread event is that prompt's class
  // check (S1); one from a subagent is not this prompt and goes the ordinary way.
  on('classic.UserPromptSubmit', async ($, e, next) => {
    const event = e as unknown as Record<string, unknown>
    const d = delivering
    if (d !== null && event.agent_id === undefined) {
      checking++
      let verdict: Verdict | 'other'
      try {
        verdict = await deliveryVerdict($, event, d)
      } catch (err) {
        debug($, `delivery check failed: ${String(err)}`)
        verdict = event.prompt === d.text ? 'doubt' : 'other' // a hook that fails is skipped by the engine: this one answers for itself
      } finally {
        checking--
      }
      noteVerdict(d, verdict)
      return verdict === 'pass' ? next(e) : { block: NOT_DELIVERED }
    }
    try {
      await noteMode($, event)
    } catch (err) {
      debug($, `mode note failed: ${String(err)}`)
    }
    return next(e)
  }).catch(($, e, next) => {
    // The engine skips a hook that throws or overruns its budget (10 s of its own time, which a wait on a queued mode run
    // accrues): a delivery check that did not answer blocks, any other run of this listener is absent as if it let through.
    if (next.called) return next(e)
    const event = e as unknown as Record<string, unknown>
    const d = delivering
    if (d !== null && event.agent_id === undefined) noteVerdict(d, event.prompt === d.text ? 'doubt' : 'other')
    if ((d !== null && event.agent_id === undefined) || checking > 0) {
      debug($, 'a delivery check did not answer: blocked')
      return { block: NOT_DELIVERED }
    }
    return undefined
  })

  on('session.end', async ($, e, next) => {
    try {
      await endReport($, e.sessionId)
    } catch (err) {
      debug($, `end report failed: ${String(err)}`)
    }
    return next(e)
  })

  // The tools run at `tool.run`, once the permission check (orch's hook, then auto mode) has allowed the call; a
  // `tool.call` handler would answer ahead of that check.
  on('tool.run', { tool: OPEN_TOOL_FULL }, ($, e) => serve($, e as unknown as Record<string, unknown>, 'open'))
  on('tool.run', { tool: SEND_TOOL_FULL }, ($, e) => serve($, e as unknown as Record<string, unknown>, 'send'))
}
