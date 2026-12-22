import { expect, mock } from 'claude-code/testing'
import type { On } from 'claude-code'
import type { Engine, MockClock } from 'claude-code/testing'
import { SLOW_TEST_MS, test } from './fixtures/budget'

import {
  agentPalette, agentPct, agentPctTail, askContext, barCells, barLayout, nestedBarW, shimmer, dividerLine, fold, goalLine, headingLine, hhmm, idleMinutes, isStale, lastActivity, lineText, mdLite,
  bytesText, indexCandidates, indexDetails, indexHeadline, indexLook, indexTarget, overallTail, parseIndex, placeText, plainInput, scopeLabel,
  sortByAttention, splitScope, isMine, spawnOf, sparkline, stepsTail, textKey,
  MEMORY_PROMPT, WAKE_TEXT, doctorAutoCount, doctorCouldNot, doctorProblems, doctorUnfixed, memoryStateOf, parseDoctor, acceptable, answerOf, answersArgv, autoPairs, historyRows, isCritical, metaText, nextInQueue, optionNote,
  pageCount, pickCurrent, pickedLabel, staleQuestion, togglePick, isChosen, isMulti, needsHoldRow, openListOf, skipFor,
  COMPACT_TOOL_FULL, COMPACT_WAKE_TEXT, busyReason,
  FRESH_TOOL_FULL, FRESH_WAKE_TEXT, freshMode, lastTalkAt, freshStepKey, lastUserTexts, seedText, NO_FRESH, replacedList, withReplaced,
  BOUNDARY_CARRY_ON, boundaryWake, freshThreshold, parseFreshDue, freshDueFile, BOUNDARY_NOT_NOW,
  HOLD_TEXT, holdPassThrough, rowTimes, rowsAfter,
  PROMOTE_TEXT, SESSIONS_SHOWN, splitSessions,
  CHANGE_WAKE_TEXT, asksBecause, changeAnswerOf, changeArgv, changeEffects, differs, kindOf, listWindow, navList, paneVisibility, sendPairs,
  sentEntry, staleChange, isLastToAsk, afterAnswers, sameAnswer, withoutWritten,
} from '../hooks/pane/lib'
import type { FreshDue, ItemState, MdLine } from '../hooks/pane/lib'
import type { DoctorReport, Draft, IndexStatus, StatusQuestion, StatusRole, StatusSession, StatusTask } from '../types'

const NOW = Date.parse('2026-10-29T10:30Z')

const PANE = {
  plugin: 'orch',
  component: 'Pane',
  requestId: 'orch-pane',
  props: {
    title: 'Orchestration',
    isFocused: false,
    bodyColumns: 60,
    placement: 'dock',
    scroll: { offset: 0, bodyRows: 60 },
    view: {},
  },
} as const

const PROGRAM = {
  id: 'app/build', repo: 'app', slug: 'build', task_dir: '~/x', repo_path: '/proj', worktree: null,
  in_cwd: true, state: 'implementing', state_words: 'Building', mode: 'standard', shape: 'roadmap', program: true,
  milestone: 'M2 (two)', milestone_no: 2, summary: '- goal: build the app', updated: null, last_log: null,
  questions_open: 0,
  running: {
    roles: [{ role: 'implementer', state: 'in_progress', step: '1', note: 'working on step(s) 2' }],
    last_spawn: { ts: '2026-10-29T10:18Z', role: 'implementer', agent: 'orch-implementer', tier: 'sonnet/high',
                  steps: ['2'], milestone: 2, returned: false },
  },
  steps: {
    plan: '~/x/m02-two/plan.md', total: 2, done: 1, percent: 50, current: ['2'],
    items: [
      { id: '1', title: 'first step', done: true, current: false, summary: 'change thing 1' },
      { id: '2', title: 'second step', done: false, current: true, summary: 'change thing 2\nand more' },
    ],
  },
  milestones: {
    done: 1, total: 3,
    items: [
      { n: 1, goal: 'first', size: 'S', state: 'done', summary: 'first' },
      { n: 2, goal: 'second', size: 'L', state: 'current', summary: 'second\nreview: code · size: L' },
      { n: 3, goal: 'third', size: 'M', state: 'pending', summary: 'third' },
    ],
  },
  overall: { percent: 43, estimate: true, basis: 'milestone size (S=1 M=2 L=4)' },
  error: null,
}

const OTHER = {
  ...PROGRAM, id: 'other/fix', repo: 'other', slug: 'fix', in_cwd: false, program: false, shape: 'single',
  milestone: null, milestone_no: null, milestones: null, summary: 'fix other',
  running: { roles: [], last_spawn: null },
  steps: { plan: null, total: null, done: null, percent: null, current: null, items: [] },
  overall: { percent: null, estimate: false, basis: 'steps' },
}

const OUTPUT = JSON.stringify({ schema: 1, generated: '2026-10-29T10:30Z', cwd: '/proj', tasks: [PROGRAM, OTHER] })

type Ran = { exitCode: number; stdout: string; stderr: string }
type World = {
  // `refuseSession`: an orch that predates `--session` (exit 1, its real stderr) for any run that carries the flag.
  refuseSession?: boolean
  // Where installed_plugins.json says `orch@orch` is installed; the plugin's own root when left out.
  installedAt?: string
  runs: string[][]; indexRuns: string[][]; opens: number; paneOpen: boolean; placed: boolean; result: Ran; index: Ran
  // `orch answers` runs (its argv), its answer, and what the orch would then print for `status`.
  answers: string[][]; answered: Ran; onAnswers: (argv: string[]) => void
  // `orch status --question-group <label>`: the stdout to give by label, and the runs.
  groups: Record<string, string | ((skip: number) => string)>; groupRuns: string[][]
  // `orch answer --change` runs and their answer; `orch status --question-ids` runs and what they print.
  changes: string[][]; changed: Ran; onChange: () => void; idRuns: string[][]; ids?: string
  toasts: string[]
  wakes: string[]; notes: string[]
  // Every prompt that reached the bottom (the whole input), the prompt box's text (`prompt.read`) and the `prompt.fill` texts.
  submits: Record<string, unknown>[]; box: string; fills: string[]
  // The tools registered, `session.compact` calls (their instructions), how many of them fail first, and the order of effects.
  tools: string[]; compacts: (string | undefined)[]; compactFails: number; order: string[]
  // `orch setting` runs, the stored value of `mythos_review` (the CLI's file, default off) and whether a `set` fails.
  settingRuns: string[][]; mythos: 'on' | 'off'; settingRefuses?: boolean
  // `orch docs enable|disable` runs, the stored value of `agent_docs`, what the command prints and whether it fails.
  docsRuns: string[][]; agentDocs: 'on' | 'off'; docsOut: string; docsFails?: boolean
  // `orch memory` runs, the value `autoMemoryEnabled` has in the project's local settings file ('false' | 'unset'), the
  // global file's value, and whether a switch fails.
  memoryRuns: string[][]; memoryLocal: 'false' | 'unset'; memoryGlobal: 'false' | 'unset'; memoryRefuses?: boolean
  // `orch doctor` runs (argv and the timeout the pane gave), what a plain run prints and what a `--fix` run prints.
  doctorRuns: { argv: string[]; timeoutMs: unknown }[]; doctor: Ran; doctorFixed: Ran; doctorHang?: Promise<void>
  // Paths `fs.exists` finds (the orch-index candidates), and what `uname -sm` prints (null: it fails).
  files: Set<string>; uname: string | null
  // The Project agents card (M5). `pa` unset: every `project-agents` call exits 1 and nothing is recorded (the worlds that
  // do not look at the card). Set: those calls and `setting get project_agent*` are answered from it and recorded in
  // `paRuns` (argv from `project-agents` or `setting` on, the project-agents mod's own tick included; the pane's poll has
  // `--session <id>` apart, the mod's `--session=<id>`). `gitRuns`: the repo read; `gitOut` null: git fails.
  pa?: { gate: Ran; list: Ran; poll: Ran; checks: Ran; settings: Record<string, string> }
  paRuns: string[][]; paFull: string[][]; gitRuns: string[][]; gitOut: string | null
  // The More tab's Project agents settings (step 5): `setting set project_agent*` fails when `paSetRefuses`; `paOnSet` runs after a
  // set that worked (a test makes the gate follow the value); `paSettingHang` holds every `setting get project_agent*` until it settles.
  // The Session settings (fresh start, instructions): the CLI's stored values (defaults as the CLI's), every `setting get|set` of
  // them in `freshRuns` (not in `settingRuns`), and whether a `set` fails.
  fresh: Record<string, string>; freshRuns: string[][]; freshRefuses?: boolean
  // `orch fresh status|done` (the boundary marker): what `status --json` reports as due, every call from `fresh` on, and whether
  // they fail. A `done` of the due key clears it.
  freshDue: Record<string, unknown> | null; freshCli: string[][]; freshCliFails?: boolean; logs: string[]
  // `orch sessions hide|unhide` runs (argv) and what they answer (the Hide of a session card).
  sessionRuns: string[][]; sessionHide: Ran
  paSetRefuses?: boolean; paOnSet?: (name: string, value: string) => void; paSettingHang?: Promise<unknown>
  // The verbs of the actions (close, focus, release, adopt, open, check ask|override), answered by this when set; it may return a
  // promise (a call that waits) or throw (a call that times out). Recorded in `paRuns` like the reads.
  paDo?: (args: string[]) => Ran | Promise<Ran>
  // A wake (`prompt.submit`) does not resolve until this settles: the turn it started is still running.
  submitHang?: Promise<unknown>
  // The pane's `orch status` reads started while this is set answer only when it settles, with what was on disk then.
  statusHang?: Promise<unknown>
  // `orch answers` and `orch answer --change` runs started while this is set write and answer only when it settles.
  writeHang?: Promise<unknown>
}

const INDEX: IndexStatus = {
  schema: 1, state: 'stale', indexing: false, indexed_commit: '2a465daf7c7c8793', head_commit: 'd5eb5b06fbd77be7',
  commits_behind: 3, indexed_at: '2026-10-29T10:27:00Z', db_bytes: 1503238554,
  counts: { files: 485942, symbols: 1200000, refs: 9000000, includes: 800000, bases: 5000, names: 70000 },
  parse_error_files: 12, parse_error_structural: 2, languages: { cpp: 400000, rust: 85942 },
  last_index: { kind: 'incremental', seconds: 0.9, extracted: 200, reused: 485742, files_per_sec: 222.2 },
  history: [
    { at: '2026-10-29T10:27:00Z', kind: 'incremental', seconds: 0.9, extracted: 200 },
    { at: '2026-10-29T09:00:00Z', kind: 'full', seconds: 9, extracted: 1000 },
  ],
  usage: {
    window_days: 7, queries: 412, by_command: { def: { n: 200, p50_ms: 4, p95_ms: 31 } }, zero_hit_pct: 8,
    stale_answer_pct: 12.5, label_mix: { resolved: 0.31, syntactic: 0.69 }, last_query_at: '2026-10-29T10:20:00Z',
  },
}
const INDEX_RAN: Ran = { exitCode: 0, stdout: JSON.stringify(INDEX), stderr: '' }

// The engine beneath the plugin: env, cwd, the command, panes, and `orch status` itself.
// `env` replaces the environment.
// Moving the mock clock (animation ticks, polls) is CPU-bound work, so every test here runs with the budget of
// fixtures/budget.ts, not the kit's 5 s; three (~1.5 to ~4 s alone) carry SLOW_TEST_MS.
// The CLI runs from the plugin's own bin: the mod reads its root from `$.plugin.root`, which in these tests is the plugin
// dir above this file (nothing is written down, so a checkout anywhere passes).
const PLUGIN_ROOT = import.meta.dir.replace(/\\/g, '/').replace(/\/tests$/, '')
const ORCH = `${PLUGIN_ROOT}/bin/orch`
function world(on: On, result: Ran = { exitCode: 0, stdout: OUTPUT, stderr: '' },
               env: Record<string, string> = { HOME: '/home/u' }): World {
  const w: World = {
    runs: [], indexRuns: [], opens: 0, paneOpen: true, placed: true, result, index: INDEX_RAN,
    answers: [], answered: { exitCode: 0, stdout: 'Q1 answered', stderr: '' }, onAnswers: () => {}, groups: {}, groupRuns: [],
    changes: [], changed: { exitCode: 0, stdout: 'Q1 changed', stderr: '' }, onChange: () => {}, idRuns: [], toasts: [], wakes: [], submits: [], box: '', fills: [], notes: [], tools: [], compacts: [], compactFails: 0, order: [], settingRuns: [], mythos: 'off', docsRuns: [], agentDocs: 'off', docsOut: 'orch docs enable: done', memoryRuns: [], memoryLocal: 'unset', memoryGlobal: 'unset',
    doctorRuns: [], doctor: { exitCode: 0, stdout: '', stderr: '' }, doctorFixed: { exitCode: 0, stdout: '', stderr: '' },
    files: new Set(['/home/u/.claude/orch-data/bin/orch-index', 'C:/home/u/.claude/orch-data/bin/orch-index.exe']), uname: 'Darwin arm64\n',
    paRuns: [], paFull: [], gitRuns: [], gitOut: '/proj/.git\n',
    fresh: { fresh_resume: 'auto', fresh_checkpoint: 'auto', fresh_adhoc: 'on', fresh_threshold_k: '250', fresh_boundary: 'auto', fresh_boundary_k: '100', instructions: 'inject', session_tracking: 'on', outline_reads: 'on', compact_grep: 'on' }, freshRuns: [],
    freshDue: null, freshCli: [], logs: [],
    sessionRuns: [], sessionHide: { exitCode: 0, stdout: 'x\n', stderr: '' },
  }
  mock.env(on, env)
  // A test host that is not Windows resolves `C:/…` against the working directory: compare from the drive letter on.
  on('fs.exists', (_, e) => ({ value: w.files.has(e.path.replace(/^.*\/(?=[A-Z]:\/)/, '')) }))
  on('session.cwd', () => ({ value: '/proj' }))
  on('session.start', (_, e) => ({ cwd: e.cwd }))
  on('ui.open', () => {
    w.opens += 1
    return { value: { isPlaced: true } }
  })
  on('ui.panes', () => ({
    value: w.paneOpen
      ? [{ id: 'orch-pane', title: 'Orchestration', isShown: w.placed, isFocused: false, isPlaced: w.placed }]
      : [],
  }))
  on('process.run', (_, e) => {
    const out = (ran: Ran) => ({ value: { ...ran, isStdoutTruncated: false, isStderrTruncated: false } })
    // The pane's repo read (`git -C <cwd> rev-parse …`).
    if (e.argv[0] === 'git') {
      w.gitRuns.push([...e.argv])
      return out({ exitCode: w.gitOut === null ? 128 : 0, stdout: w.gitOut ?? '', stderr: w.gitOut === null ? 'fatal: not a git repository' : '' })
    }
    // The project-agents mod's own tick (its `gate` read, every 8 s) is not the pane's poll: with no `pa` it fails here, and is not counted.
    if (e.argv.includes('project-agents')) {
      if (!w.pa) return out({ exitCode: 1, stdout: '', stderr: 'no gate here' })
      const args = e.argv.slice(e.argv.indexOf('project-agents'))
      w.paRuns.push(args)
      w.paFull.push([...e.argv])
      if (args[1] === 'gate') return out(w.pa.gate)
      if (args[1] === 'list') return out(w.pa.list)
      if (args[1] === 'check' && args[2] === 'list') return out(w.pa.checks)
      // the project-agents mod's own poll (`--session=<id>`) has nothing to say; the pane's is `--session <id>`
      if (args[1] === 'poll') return out(args.some(a => a.startsWith('--session=')) ? { exitCode: 0, stdout: '{"inbox":[],"notices":[],"held":[]}', stderr: '' } : w.pa.poll)
      if (w.paDo) {
        const done = w.paDo(args)
        return done instanceof Promise ? done.then(out) : out(done)
      }
      return out({ exitCode: 1, stdout: '', stderr: `orch: no answer for ${args.join(' ')}` })
    }
    if (w.pa && e.argv.includes('setting') && /^project_agent/.test(e.argv[e.argv.indexOf('setting') + 2] ?? '')) {
      const args = e.argv.slice(e.argv.indexOf('setting'))
      w.paRuns.push(args)
      w.paFull.push([...e.argv])
      if (args[1] === 'set') {
        if (w.paSetRefuses) return out({ exitCode: 1, stdout: '', stderr: 'orch: the setting file is read-only\n' })
        w.pa.settings[args[2]!] = args[3]!
        w.paOnSet?.(args[2]!, args[3]!)
        return out({ exitCode: 0, stdout: `${args[3]}\n`, stderr: '' })
      }
      const value = w.pa.settings[args[2]!]
      const answer = out(value === undefined ? { exitCode: 1, stdout: '', stderr: 'orch: no such setting' } : { exitCode: 0, stdout: `${value}\n`, stderr: '' })
      return w.paSettingHang ? w.paSettingHang.then(() => answer) : answer
    }
    if (e.argv[0] === 'uname') {
      return { value: { exitCode: w.uname === null ? 1 : 0, stdout: w.uname ?? '', stderr: '', isStdoutTruncated: false, isStderrTruncated: false } }
    }
    // The About probes: `--version` of orch and orch-index, and a python one-liner for installed_plugins.json
    // (it prints the installPath and the gitCommitSha of `orch@orch`; `w.installedAt` is where it says it is installed).
    if (e.argv.includes('--version') || e.argv.includes('-c')) {
      const out = e.argv.includes('-c')
        ? `${w.installedAt ?? PLUGIN_ROOT} abc1234def56789`
        : e.argv[0]?.includes('orch-index') ? 'orch-index 0.2.0' : 'orch 0.1.0'
      return { value: { exitCode: 0, stdout: out, stderr: '', isStdoutTruncated: false, isStderrTruncated: false } }
    }
    if (e.argv.includes('doctor')) {
      w.doctorRuns.push({ argv: [...e.argv], timeoutMs: (e as { init?: { timeoutMs?: unknown } }).init?.timeoutMs })
      const answer = () => ({ value: { ...(e.argv.includes('--fix') ? w.doctorFixed : w.doctor), isStdoutTruncated: false, isStderrTruncated: false } })
      return w.doctorHang ? w.doctorHang.then(answer) : answer()
    }
    if (e.argv.includes('memory')) {
      // `orch memory status --json | auto-off | auto-on --project <cwd>`: the project's local settings file is a field of the world.
      const verb = e.argv[e.argv.indexOf('memory') + 1]
      w.memoryRuns.push([...e.argv])
      if (verb === 'auto-off' && !w.memoryRefuses) w.memoryLocal = 'false'
      if (verb === 'auto-on' && !w.memoryRefuses) w.memoryLocal = 'unset'
      const out = verb === 'status'
        ? JSON.stringify({
          project: '/proj', folder: null,
          settings: [
            { source: 'project local', file: '/proj/.claude/settings.local.json', value: w.memoryLocal },
            { source: 'project shared', file: '/proj/.claude/settings.json', value: 'no file' },
            { source: 'global', file: '/home/u/.claude/settings.json', value: w.memoryGlobal },
          ],
          env: { name: 'CLAUDE_CODE_DISABLE_AUTO_MEMORY', value: 'unset' },
          live: { state: 'not yet verified', why: 'no session started after the settings change', since: null },
        })
        : `${verb} done\n`
      return { value: { exitCode: verb !== 'status' && w.memoryRefuses ? 1 : 0, stdout: out, stderr: '', isStdoutTruncated: false, isStderrTruncated: false } }
    }
    if (e.argv.includes('docs')) {
      // `orch docs enable|disable`: flips the CLI's `agent_docs` unless it fails, and prints its lines.
      const verb = e.argv[e.argv.indexOf('docs') + 1]
      w.docsRuns.push([...e.argv])
      if (!w.docsFails) w.agentDocs = verb === 'enable' ? 'on' : 'off'
      return { value: { exitCode: w.docsFails ? 1 : 0, stdout: w.docsFails ? '' : `wrote a hook\n${w.docsOut}\n`, stderr: w.docsFails ? 'orch: could not write the hooks\n' : '', isStdoutTruncated: false, isStderrTruncated: false } }
    }
    if (e.argv.includes('sessions') && e.argv.includes('hide')) {
      w.sessionRuns.push([...e.argv])
      return { value: { ...w.sessionHide, isStdoutTruncated: false, isStderrTruncated: false } }
    }
    const fresh = e.argv.indexOf('fresh')
    if (fresh >= 0 && ['status', 'done'].includes(e.argv[fresh + 1] ?? '')) {
      const args = e.argv.slice(fresh)
      w.freshCli.push(args)
      if (w.freshCliFails) return out({ exitCode: 1, stdout: '', stderr: 'orch: fresh failed\n' })
      if (args[1] === 'done') {
        if (w.freshDue && w.freshDue.key === args[2]) w.freshDue = null
        return out({ exitCode: 0, stdout: `done: ${args[2]}\n`, stderr: '' })
      }
      return out({ exitCode: 0, stdout: JSON.stringify({ session: null, due: w.freshDue, tokens: null, bar: 100000 }), stderr: '' })
    }
    if (e.argv.includes('setting') && /^(fresh_|instructions$|session_tracking$|outline_reads$|compact_grep$)/.test(e.argv[e.argv.indexOf('setting') + 2] ?? '')) {
      const [verb, name, value] = e.argv.slice(e.argv.indexOf('setting') + 1)
      w.freshRuns.push([...e.argv])
      if (verb === 'set') {
        if (w.freshRefuses) return out({ exitCode: 1, stdout: '', stderr: 'orch: setting is not writable here\n' })
        w.fresh[name!] = value!
        return out({ exitCode: 0, stdout: `${value}\n`, stderr: '' })
      }
      return out({ exitCode: 0, stdout: `${w.fresh[name!]}\n`, stderr: '' })
    }
    if (e.argv.includes('setting')) {
      // `orch setting get|set mythos_review`: the CLI's own file, here a field of the world.
      const [verb, name, value] = e.argv.slice(e.argv.indexOf('setting') + 1)
      w.settingRuns.push([...e.argv])
      // Without `pa` the Project agents settings are not there (the generic answer below is the mythos value).
      if (/^project_agent/.test(name ?? '')) return { value: { exitCode: 1, stdout: '', stderr: 'orch: no such setting', isStdoutTruncated: false, isStderrTruncated: false } }
      if (verb === 'set' && name === 'mythos_review' && !w.settingRefuses) w.mythos = value === 'on' ? 'on' : 'off'
      const out = verb === 'get' && name === 'agent_docs' ? `${w.agentDocs}\n` : verb === 'get' ? `${w.mythos}\n` : verb === 'set' && !w.settingRefuses ? `${value}\n` : ''
      return { value: { exitCode: verb === 'set' && w.settingRefuses ? 1 : 0, stdout: out, stderr: '', isStdoutTruncated: false, isStderrTruncated: false } }
    }
    if (e.argv.includes('answers')) {
      w.answers.push([...e.argv])
      w.order.push('answers')
      const write = () => {
        if (w.answered.exitCode === 0) w.onAnswers([...e.argv])
        return { value: { ...w.answered, isStdoutTruncated: false, isStderrTruncated: false } }
      }
      return w.writeHang ? w.writeHang.then(write) : write()
    }
    if (e.argv.includes('answer') && e.argv.includes('--change')) {
      w.changes.push([...e.argv])
      w.order.push('change')
      const write = () => {
        if (w.changed.exitCode === 0) w.onChange()
        return { value: { ...w.changed, isStdoutTruncated: false, isStderrTruncated: false } }
      }
      return w.writeHang ? w.writeHang.then(write) : write()
    }
    if (e.argv.includes('--question-ids')) {
      w.idRuns.push([...e.argv])
      return { value: { exitCode: w.ids === undefined ? 1 : 0, stdout: w.ids ?? '', stderr: '', isStdoutTruncated: false, isStderrTruncated: false } }
    }
    const group = e.argv.indexOf('--question-group')
    if (group >= 0) {
      w.groupRuns.push([...e.argv])
      const given = w.groups[e.argv[group + 1] ?? '']
      const skip = e.argv.indexOf('--question-skip')
      const out = typeof given === 'function' ? given(skip >= 0 ? Number(e.argv[skip + 1]) : 0) : given
      return { value: { exitCode: out === undefined ? 1 : 0, stdout: out ?? '', stderr: '', isStdoutTruncated: false, isStderrTruncated: false } }
    }
    const isIndex = e.argv.some(a => /orch-index[^/]*$/.test(a))
    ;(isIndex ? w.indexRuns : w.runs).push([...e.argv])
    const ran = isIndex ? w.index
      : w.refuseSession && e.argv.includes('--session') ? { exitCode: 1, stdout: '', stderr: "orch: unrecognized argument '--session'" }
      : w.result
    const read = () => ({ value: { ...ran, isStdoutTruncated: false, isStderrTruncated: false } })
    return !isIndex && w.statusHang ? w.statusHang.then(read) : read()
  })
  on('turn.complete', () => ({ text: '' }))
  on('prompt.read', () => ({ value: { text: w.box, cursor: w.box.length } }))
  on('prompt.fill', (_, e) => {
    w.fills.push(e.text)
    w.box = e.text
    return { isFilled: true } as never
  })
  on('prompt.submit', async (_, e) => {
    w.submits.push({ ...e })
    w.wakes.push(e.text)
    w.order.push('wake')
    await w.submitHang
    return { text: e.text }
  })
  on('ui.notify', (_, e) => {
    w.notes.push(e.text)
    return { value: { isSent: true as const, channel: 'kitty' as const } }
  })
  on('ui.toast', (_, e) => { w.toasts.push(JSON.stringify(e)); return { value: undefined } })
  on('tool.register', (_, e) => {
    w.tools.push(e.name)
    return { value: { tool: `mcp__orch__${e.name}` } }
  })
  on('session.compact', (_, e) => {
    if (w.compactFails > 0) {
      w.compactFails -= 1
      throw new Error('a turn is running')
    }
    w.compacts.push(e.instructions)
    w.order.push('compact')
    return { messages: [{ role: 'user' as const, text: 'summary', toolUses: [] }] }
  })
  return w
}

async function start($: Engine, clock: MockClock) {
  await $.session.start({ cwd: '/proj', surface: 'desktop', isInteractive: true })
  await clock.settle()
}

test('shows the repo task with bars, markers and the running line, on every surface', async ($, on) => {
  const clock = mock.clock(on, { now: NOW })
  const w = world(on)
  await start($, clock)
  expect(w.runs).toEqual([[ORCH, 'status', '--json', '--cwd', '/proj']])
  expect(w.indexRuns).toEqual([['/home/u/.claude/orch-data/bin/orch-index', 'status', '--json', '--repo', '/proj']])
  expect(w.opens).toBe(1)

  for (const surface of ['terminal', 'desktop'] as const) {
    const ui = await $.ui.mount({ ...PANE, surface })
    expect((await ui.find({ type: 'Text', text: /^Steps/ }))?.text).toBe('Steps    ████████████░░░░░░░░░░░░  1/2 · 50%')
    expect((await ui.find({ type: 'Text', text: /^Overall/ }))?.text).toBe('Overall  ██████████░░░░░░░░░░░░░░   43%  estimate')
    expect((await ui.find({ type: 'Text', text: /implementer/ }))?.text).toMatch(/^[⠋⠙⠹⠸⠼⠴⠦⠧⠇⠏] implementer$/)
    expect((await ui.find({ type: 'Text', text: /^sonnet/ }))?.text).toBe('sonnet/high')
    // The spawn lists its steps, so the status file's older `last: 1` is left out.
    expect((await ui.find({ type: 'Text', text: /^ {2}steps/ }))?.text).toBe('  steps 2 · running 12m')
    expect((await ui.find({ type: 'Button', key: 'ms:app/build:1' }))?.text).toMatch(/^✓ M1 first/)
    expect((await ui.find({ type: 'Button', key: 'ms:app/build:2' }))?.text).toMatch(/^▶ M2 second.*L/)
    expect((await ui.find({ type: 'Button', key: 'ms:app/build:3' }))?.text).toMatch(/^· M3 third/)
    expect((await ui.find({ type: 'Button', key: 'step:app/build:2' }))?.text).toMatch(/^[⠋⠙⠹⠸⠼⠴⠦⠧⠇⠏] 2 second step/)
    expect(await ui.find({ type: 'Button', key: 'task:other/fix' })).toBeUndefined()
    await ui.unmount()
  }
})

test('on Windows it runs orch through python from USERPROFILE, not HOME', async ($, on) => {
  const clock = mock.clock(on, { now: NOW })
  const w = world(on, undefined, { OS: 'Windows_NT', USERPROFILE: 'C:\\home\\u', HOME: '/c/home/u' })
  await start($, clock)
  expect(w.runs).toEqual([['python', ORCH, 'status', '--json', '--cwd', '/proj']])
  expect(w.indexRuns).toEqual([['C:/home/u/.claude/orch-data/bin/orch-index.exe', 'status', '--json', '--repo', '/proj']])
  const ui = await $.ui.mount({ ...PANE, surface: 'terminal' })
  expect(await ui.find({ type: 'Text', text: /could not run/ })).toBeUndefined()
  await ui.unmount()
})

test('the bundled orch-index wins over orch-data/bin, as the launcher orders them (Windows too)', async ($, on) => {
  const clock = mock.clock(on, { now: NOW })
  const w = world(on, undefined, { OS: 'Windows_NT', USERPROFILE: 'C:\\home\\u' })
  // A fresh install: nothing in orch-data/bin, only the binary the plugin ships.
  w.files = new Set([`${PLUGIN_ROOT}/bin/vendor/orch-index-x86_64-pc-windows-msvc.exe`])
  await start($, clock)
  expect(w.indexRuns).toEqual([[`${PLUGIN_ROOT}/bin/vendor/orch-index-x86_64-pc-windows-msvc.exe`, 'status', '--json', '--repo', '/proj']])
  const ui = await $.ui.mount({ ...PANE, surface: 'desktop' })
  await ui.press({ key: 'tab:more' })
  const all = (await ui.findAll({ type: 'Text', text: /./ })).map(t => t.text).join('\n')
  expect(all).not.toContain('not installed')
  expect(all).toContain('v0.2.0')
  await ui.unmount()
})

test('orch-index: ORCH_INDEX_REAL first, ORCH_DATA moves the data folder, and the bare name when nothing exists', async ($, on) => {
  const clock = mock.clock(on, { now: NOW })
  const w = world(on, undefined, { HOME: '/home/u', ORCH_DATA: '/data', ORCH_INDEX_REAL: '/opt/bin/orch-index' })
  w.files = new Set(['/data/bin/orch-index'])
  await start($, clock)
  expect(w.indexRuns[0]?.[0]).toBe('/data/bin/orch-index')
  w.files.add('/opt/bin/orch-index')
  await clock.advance(8000)
  expect(w.indexRuns.at(-1)?.[0]).toBe('/opt/bin/orch-index')
  w.files.clear()
  await clock.advance(8000)
  expect(w.indexRuns.at(-1)?.[0]).toBe('orch-index')
})

test('indexTarget and indexCandidates follow the launcher table', () => {
  expect(indexTarget(false, 'Darwin arm64\n')).toBe('aarch64-apple-darwin')
  expect(indexTarget(false, 'Darwin x86_64')).toBe('x86_64-apple-darwin')
  expect(indexTarget(false, 'Linux x86_64')).toBe('x86_64-unknown-linux-musl')
  expect(indexTarget(false, 'Linux aarch64')).toBe('aarch64-unknown-linux-musl')
  expect(indexTarget(false, 'FreeBSD amd64')).toBe('')
  expect(indexTarget(false, null)).toBe('')
  expect(indexTarget(true, null)).toBe('x86_64-pc-windows-msvc')
  expect(indexCandidates({ root: 'C:\\p', home: 'C:\\h', windows: true, target: 'x86_64-pc-windows-msvc' }))
    .toEqual(['C:/p/bin/vendor/orch-index-x86_64-pc-windows-msvc.exe', 'C:/h/.claude/orch-data/bin/orch-index.exe'])
  expect(indexCandidates({ root: '/p', home: '/h', windows: false, target: '' })).toEqual(['/h/.claude/orch-data/bin/orch-index'])
})

test('the scope button shows and hides the other tasks', async ($, on) => {
  const clock = mock.clock(on, { now: NOW })
  world(on)
  await start($, clock)
  for (const surface of ['terminal', 'desktop'] as const) {
    const ui = await $.ui.mount({ ...PANE, surface })
    await ui.press({ key: 'scope' })
    expect((await ui.find({ type: 'Button', key: 'task:other/fix' }))?.text).toMatch(/other\/fix/)
    await ui.press({ key: 'scope' })
    expect(await ui.find({ type: 'Button', key: 'task:other/fix' })).toBeUndefined()
    await ui.unmount()
  }
})

test('a step row expands to its summary and folds again', async ($, on) => {
  const clock = mock.clock(on, { now: NOW })
  world(on)
  await start($, clock)
  for (const surface of ['terminal', 'desktop'] as const) {
    const ui = await $.ui.mount({ ...PANE, surface })
    expect(await ui.find({ type: 'Text', text: /change thing 2/ })).toBeUndefined()
    await ui.press({ key: 'step:app/build:2' })
    expect((await ui.find({ type: 'Text', text: /change thing 2/ }))?.text).toBe('change thing 2')
    expect((await ui.find({ type: 'Text', text: /and more/ }))?.text).toBe('and more')
    await ui.press({ key: 'step:app/build:2' })
    expect(await ui.find({ type: 'Text', text: /change thing 2/ })).toBeUndefined()
    await ui.unmount()
  }
})

test('a failing orch status shows its error line', async ($, on) => {
  const clock = mock.clock(on, { now: NOW })
  const w = world(on, { exitCode: 1, stdout: '', stderr: "orch: invalid choice: 'status'\nusage: …" })
  await start($, clock)
  expect(w.opens).toBe(0)
  for (const surface of ['terminal', 'desktop'] as const) {
    const ui = await $.ui.mount({ ...PANE, surface })
    expect((await ui.find({ type: 'Text', text: /orch status failed/ }))?.text).toBe(
      "orch status failed: orch: invalid choice: 'status'",
    )
    await ui.unmount()
  }
})

test('polls every 8 s only while the pane is open', async ($, on) => {
  const clock = mock.clock(on, { now: NOW })
  const w = world(on)
  await start($, clock)
  expect(w.runs.length).toBe(1)
  await clock.advance(8000)
  expect(w.runs.length).toBe(2)
  w.paneOpen = false
  await clock.advance(8000)
  expect(w.runs.length).toBe(2)
})

test('the running spinner turns while open and a role runs, and stops when idle or closed', async ($, on) => {
  const clock = mock.clock(on, { now: NOW })
  const w = world(on)
  await start($, clock)
  const ui = await $.ui.mount({ ...PANE, surface: 'terminal' })
  const glyph = async () => (await ui.find({ type: 'Text', text: /implementer/ }))?.text?.[0]
  const first = await glyph()
  await clock.advance(120)
  const second = await glyph()
  expect(second).not.toBe(first)
  w.paneOpen = false
  await clock.advance(360)
  expect(await glyph()).toBe(second)
})

test('an idle task does not spin', async ($, on) => {
  const clock = mock.clock(on, { now: NOW })
  const idle = JSON.stringify({ schema: 1, generated: '2026-10-29T10:30Z', cwd: '/proj', tasks: [{ ...OTHER, in_cwd: true }] })
  world(on, { exitCode: 0, stdout: idle, stderr: '' })
  await start($, clock)
  const ui = await $.ui.mount({ ...PANE, surface: 'terminal' })
  const before = (await ui.find({ type: 'Button', key: 'task:other/fix' }))?.text
  await clock.advance(1200)
  expect((await ui.find({ type: 'Button', key: 'task:other/fix' }))?.text).toBe(before)
})

test('an open pane that waits undrawn is not polled', async ($, on) => {
  const clock = mock.clock(on, { now: NOW })
  const w = world(on)
  w.placed = false
  await start($, clock)
  expect(w.runs.length).toBe(1)
  await clock.advance(16000)
  await $.turn.complete({ answer: '', durationMs: 1, isAborted: false, turnId: 't1', reason: 'answer' })
  await clock.settle()
  expect(w.runs.length).toBe(1)
  w.placed = true
  await clock.advance(8000)
  expect(w.runs.length).toBe(2)
})

test('a finished turn refreshes the open pane', async ($, on) => {
  const clock = mock.clock(on, { now: NOW })
  const w = world(on)
  await start($, clock)
  await $.turn.complete({ answer: '', durationMs: 1, isAborted: false, turnId: 't1', reason: 'answer' })
  await clock.settle()
  expect(w.runs.length).toBe(2)
  w.paneOpen = false
  await $.turn.complete({ answer: '', durationMs: 1, isAborted: false, turnId: 't2', reason: 'answer' })
  await clock.settle()
  expect(w.runs.length).toBe(2)
})

// -- the Project agents card's reads (M5 step 2) ---------------------------------------------------------

const PA_ME = '33333333-3333-4333-8333-333333333333'
const paOk = (value: unknown): Ran => ({ exitCode: 0, stdout: typeof value === 'string' ? value : JSON.stringify(value), stderr: '' })
const paGate = (value: 'auto' | 'offer' | 'off', why: 'setting' | 'no-terminal' | null = null): Ran =>
  paOk({ v: 1, value, setting: value === 'off' && why === 'no-terminal' ? 'auto' : value, stored: true, terminal: why === 'no-terminal' ? null : 'luneterm', why, detail: why === 'no-terminal' ? 'LUNETERM_BIN is not set' : null })

// A world whose `project-agents` answers come from `w.pa`; the session id is a UUID.
function paWorld(on: On, sessionId: string | null = PA_ME) {
  on('session.id', () => { if (sessionId === null) throw new Error('no session id'); return { value: sessionId } })
  const clock = mock.clock(on, { now: NOW })
  const w = world(on)
  w.pa = {
    gate: paGate('auto'), list: paOk({ v: 1, sessions: 'ok', agents: [], unmanaged: [], unreadable: [] }),
    poll: paOk({ inbox: [], notices: [], held: [] }), checks: paOk({ v: 1, checks: [], unreadable: [] }),
    settings: { project_agents: 'auto', project_agents_max: '6', project_agent_idle_min: '30' },
  }
  return { w, clock }
}
// What the pane itself ran: the project-agents mod's tick adds its own `gate` and `poll --session=<id>` to `paRuns`.
const paneRuns = (w: World) => w.paRuns.filter(a => !a.some(x => x.startsWith('--session=')))
const startsWith = (argv: string[], ...words: string[]) => words.every((word, i) => argv[i] === word)
const verbCount = (w: World, ...words: string[]) => paneRuns(w).filter(a => startsWith(a, ...words)).length
const readsOf = (w: World) => ({
  gate: verbCount(w, 'project-agents', 'gate'), list: verbCount(w, 'project-agents', 'list'), poll: verbCount(w, 'project-agents', 'poll'),
  checks: verbCount(w, 'project-agents', 'check', 'list'), settings: verbCount(w, 'setting'),
})

test('card reads, gate on: list, poll and check list beside the gate, each tick, with their exact argv', async ($, on) => {
  const { w, clock } = paWorld(on)
  await start($, clock)
  // the first read (pane start): the gate, the three answers, and the three settings once
  expect(paneRuns(w).filter(a => a[0] === 'project-agents' && a[1] !== 'gate')).toEqual([
    ['project-agents', 'list', '--json'],
    ['project-agents', 'poll', '--session', PA_ME, '--json'],
    ['project-agents', 'check', 'list', '--json'],
  ].sort((x, y) => paneRuns(w).findIndex(a => a.join() === x.join()) - paneRuns(w).findIndex(a => a.join() === y.join())))
  expect(paneRuns(w).filter(a => a[0] === 'setting')).toEqual([
    ['setting', 'get', 'project_agents'], ['setting', 'get', 'project_agents_max'], ['setting', 'get', 'project_agent_idle_min'],
  ])
  expect(w.gitRuns).toEqual([['git', '-C', '/proj', 'rev-parse', '--path-format=absolute', '--git-common-dir']])
  w.paRuns.length = 0
  await clock.advance(8000)
  const one = readsOf(w)
  expect(one).toMatchObject({ list: 1, poll: 1, checks: 1, settings: 0 })
  expect(one.gate).toBeGreaterThanOrEqual(1)
  await clock.advance(8000)
  expect(readsOf(w)).toMatchObject({ list: 2, poll: 2, checks: 2, settings: 0 })
  // never `--ack`, a reply, or any other verb
  const all = w.paRuns.flat()
  for (const word of ['--ack', 'reply', 'override', 'forget', 'send', 'close', 'open', 'adopt', 'release', 'focus']) expect(all).not.toContain(word)
  expect(w.gitRuns).toHaveLength(1) // the repo is read at start, not per tick
})

test('card reads, gate off: only the gate runs, each tick', async ($, on) => {
  const { w, clock } = paWorld(on)
  w.pa!.gate = paGate('off', 'setting')
  await start($, clock)
  await clock.advance(8000)
  await clock.advance(8000)
  expect(w.paRuns.length).toBeGreaterThan(0)
  expect(w.paRuns.every(a => startsWith(a, 'project-agents', 'gate'))).toBe(true)
})

const GATE_ONLY: [string, (w: World) => void][] = [
  ['fails', w => { w.pa!.gate = { exitCode: 1, stdout: '', stderr: 'orch: broken' } }],
  ['is not JSON', w => { w.pa!.gate = paOk('not json') }],
  ['has a bad value', w => { w.pa!.gate = paOk({ v: 1, value: 'sometimes' }) }],
  ['says no terminal', w => { w.pa!.gate = paGate('off', 'no-terminal') }],
]
for (const [what, make] of GATE_ONLY) {
  test(`card reads: a gate that ${what}: only the gate runs`, async ($, on) => {
    const { w, clock } = paWorld(on)
    make(w)
    await start($, clock)
    await clock.advance(8000)
    expect(paneRuns(w).length).toBeGreaterThan(0)
    expect(paneRuns(w).every(a => startsWith(a, 'project-agents', 'gate'))).toBe(true)
  })
}

for (const [label, id] of [['not a UUID', 'sess-1'], ['upper case', 'ABCDEFAB-1111-4111-8111-111111111111'], ['missing', null]] as const) {
  test(`card reads: a session id that is ${label}: only the gate runs`, async ($, on) => {
    const { w, clock } = paWorld(on, id)
    await start($, clock)
    await clock.advance(8000)
    expect(paneRuns(w).length).toBeGreaterThan(0)
    expect(paneRuns(w).every(a => startsWith(a, 'project-agents', 'gate'))).toBe(true)
  })
}

test('card reads: nothing from the card runs while the pane is closed or waits undrawn', async ($, on) => {
  const { w, clock } = paWorld(on)
  await start($, clock)
  w.paneOpen = false
  w.paRuns.length = 0
  await clock.advance(16000)
  await $.turn.complete({ answer: '', durationMs: 1, isAborted: false, turnId: 't1', reason: 'answer' })
  await clock.settle()
  // the project-agents mod's own tick still reads its gate; the card's list, poll and check list do not run
  expect(readsOf(w)).toMatchObject({ list: 0, poll: 0, checks: 0, settings: 0 })
  w.paneOpen = true
  w.placed = false
  await clock.advance(16000)
  expect(readsOf(w)).toMatchObject({ list: 0, poll: 0, checks: 0 })
  w.placed = true
  await clock.advance(8000)
  expect(readsOf(w)).toMatchObject({ list: 1, poll: 1, checks: 1 })
})

test('card reads: a finished turn reads them at once', async ($, on) => {
  const { w, clock } = paWorld(on)
  await start($, clock)
  w.paRuns.length = 0
  await $.turn.complete({ answer: '', durationMs: 1, isAborted: false, turnId: 't1', reason: 'answer' })
  await clock.settle()
  expect(readsOf(w)).toMatchObject({ list: 1, poll: 1, checks: 1, settings: 0 })
})

test('card reads: the settings are read when the gate first reads on, not again until it turns off and on', async ($, on) => {
  const { w, clock } = paWorld(on)
  w.pa!.gate = paGate('off', 'setting')
  await start($, clock)
  expect(readsOf(w)).toMatchObject({ list: 0, settings: 0 })
  w.pa!.gate = paGate('auto')
  await clock.advance(8000)
  expect(readsOf(w)).toMatchObject({ list: 1, poll: 1, checks: 1, settings: 3 })
  await clock.advance(8000)
  expect(readsOf(w)).toMatchObject({ list: 2, settings: 3 })
  w.pa!.gate = paGate('off', 'setting')
  await clock.advance(8000)
  expect(readsOf(w)).toMatchObject({ list: 2, settings: 3 })
  w.pa!.gate = paGate('offer')
  await clock.advance(8000)
  expect(readsOf(w)).toMatchObject({ list: 3, settings: 6 })
})

test('card reads: one failing read does not stop the others', async ($, on) => {
  const { w, clock } = paWorld(on)
  w.pa!.list = { exitCode: 1, stdout: '', stderr: 'orch: cannot read the project agent store' }
  w.pa!.checks = paOk('{"v":1}')
  await start($, clock)
  w.paRuns.length = 0
  await clock.advance(8000)
  expect(readsOf(w)).toMatchObject({ list: 1, poll: 1, checks: 1 })
})

test('card reads: the repo read fails quietly', async ($, on) => {
  const { w, clock } = paWorld(on)
  w.gitOut = null
  await start($, clock)
  expect(w.gitRuns).toEqual([['git', '-C', '/proj', 'rev-parse', '--path-format=absolute', '--git-common-dir']])
  expect(readsOf(w)).toMatchObject({ list: 1 })
})

test('card reads on Windows run orch through python', async ($, on) => {
  on('session.id', () => ({ value: PA_ME }))
  const clock = mock.clock(on, { now: NOW })
  const w = world(on, undefined, { OS: 'Windows_NT', USERPROFILE: 'C:\\home\\u', HOME: '/c/home/u' })
  w.pa = { gate: paGate('auto'), list: paOk({ v: 1, sessions: 'ok', agents: [], unmanaged: [], unreadable: [] }), poll: paOk({ inbox: [], notices: [], held: [] }), checks: paOk({ v: 1, checks: [], unreadable: [] }), settings: { project_agents: 'auto' } }
  await start($, clock)
  expect(readsOf(w)).toMatchObject({ gate: 1, list: 1, poll: 1, checks: 1, settings: 3 })
  expect(w.paFull.length).toBeGreaterThan(0)
  expect(w.paFull.every(a => a[0] === 'python' && a[1] === ORCH)).toBe(true)
})

// -- the Project agents card, drawn (M5 step 3) ----------------------------------------------------------

const paUid = (n: number) => `00000000-0000-4000-8000-${String(n).padStart(12, '0')}`
const paAid = (n: number) => `pa-${String(n).padStart(12, '0')}`
const paAgo = (min: number) => new Date(NOW - min * 60000).toISOString().replace(/\.\d+Z$/, 'Z')
const PA_REPO = '/home/u/luneterm'
const PA_OTHER = '22222222-2222-4222-8222-222222222222'
type PaRaw = Record<string, unknown>
function paRec(n: number, fields: PaRaw = {}): PaRaw {
  return {
    v: 1, id: paAid(n), repo_root: `/home/u/repo${n}`, task: 'general', session_id: paUid(1000 + n), name: `repo${n}: general`, origin: 'opened', cwd: `/home/u/repo${n}`,
    worktree: null, root: { session_id: PA_ME, repo_root: PA_REPO }, terminal: { kind: 'luneterm', instance: 'i', tab_id: n + 1, group: 'g', by_orch: true },
    owners: [{ session_id: PA_ME, repo_root: PA_REPO, agent_id: null, since: paAgo(60) }], state: 'idle', state_at: paAgo(12), question: null, user_input_at: null,
    served_at: null, compacted_at: null, closed_reason: null, close_blocked: null,
    derived: { shown: fields.state ?? 'idle', twin: false, live: true, close_blocked: null }, ...fields,
  }
}
const paList = (agents: PaRaw[], extra: PaRaw = {}) => paOk({ v: 1, sessions: 'ok', agents, unmanaged: [], unreadable: [], ...extra })

// The approved mockup's sample: two repos below this session's, a child with a question, an idle agent that closes in 18m,
// an adopted served agent, unmanaged sessions (one is this session's own, one is part of a chain), a closed agent that did
// not open, an open check by this session, two notices, and a repo the card does not show (a suggestion for Add).
function cardWorld(on: On) {
  const { w, clock } = paWorld(on)
  w.gitOut = `${PA_REPO}/.git\n`
  const tab = paRec(1, { task: 'tab-labels', repo_root: '/home/u/luneui-rs', state: 'working', state_at: paAgo(4) })
  const fix = paRec(2, {
    task: 'publish-fix', repo_root: '/home/u/lunepack-rs', state: 'question', state_at: paAgo(2), question: { kind: 'push', text: 'Push 2 commits to origin/main?' },
    owners: [{ session_id: tab.session_id, repo_root: '/home/u/luneui-rs', agent_id: tab.id, since: paAgo(30) }],
  })
  const dark = paRec(3, { task: 'dark-glass', repo_root: '/home/u/luneui-rs', state: 'idle', state_at: paAgo(12) })
  const weekly = paRec(4, {
    task: 'weekly-report', repo_root: '/home/u/lunestats', origin: 'adopted', state: 'idle', state_at: paAgo(5), served_at: paAgo(5),
    terminal: { kind: 'luneterm', instance: 'i', tab_id: 9, group: 'g', by_orch: false },
  })
  const cache = paRec(5, { task: 'glyph-cache', repo_root: '/home/u/lune-rs', state: 'closed', state_at: paAgo(60), closed_reason: 'open-failed: no tab' })
  const away = paRec(6, { task: 'general', repo_root: '/home/u/browser-app', root: { session_id: PA_OTHER, repo_root: '/elsewhere' }, owners: [{ session_id: PA_OTHER, repo_root: '/elsewhere', agent_id: null, since: paAgo(60) }] })
  w.pa!.list = paList([tab, fix, dark, weekly, cache, away], {
    unmanaged: [
      { session_id: PA_ME, name: 'this session', cwd: PA_REPO },
      { session_id: paUid(77), name: 'lunecrypto', cwd: '/home/u/lunecrypto' },
      { session_id: paUid(78), name: 'chain', cwd: '/home/u/chain', adoptable: false },
    ],
  })
  w.pa!.poll = paOk({
    inbox: [], held: [],
    notices: [
      { seq: 1, name: 'lunepack-rs', text: 'lunepack-rs has a question', kind: 'question', at: paAgo(2) },
      { seq: 2, name: 'lune-rs', text: 'lune-rs closed itself', kind: 'closed-idle', at: paAgo(60) },
    ],
  })
  w.pa!.checks = paOk({
    v: 1, unreadable: [],
    checks: [{
      v: 1, id: 'ck-000000000001', by: PA_ME, repo: PA_REPO, action: 'merge', target: { branch: 'main' }, asked: [{ session_id: paUid(55), reply: null }],
      affected: [{ kind: 'session', id: paUid(55), name: 'lunestats', why: 'changes the same files', ask: paUid(55) }], unknown: [], blockers: [],
      state: 'open', created: paAgo(1), decided_at: null, overridden_at: null, overridden_by: null,
    }],
  })
  return { w, clock }
}
const ROOM = 60 - 4
const textsOf = async (ui: { findAll: (q: { type: string; text: RegExp }) => Promise<{ text?: string }[]> }) =>
  (await ui.findAll({ type: 'Text', text: /./ })).map(t => t.text ?? '')

const paTexts = async (ui: Parameters<typeof textsOf>[0]) => (await textsOf(ui)).join('\n')
const paButtonText = async (ui: { find: (q: { type: string; key: string }) => Promise<{ text?: string } | undefined> }, key: string) =>
  (await ui.find({ type: 'Button', key }))?.text

test('the card: header, every divider and every row of the mockup sample', async ($, on) => {
  const { w, clock } = cardWorld(on)
  await start($, clock)
  for (const surface of ['terminal', 'desktop'] as const) {
    const ui = await $.ui.mount({ ...PANE, surface })
    const lines = await textsOf(ui)
    const has = (line: string) => expect(lines).toContain(line)
    // `this session` holds the card alone: the task of the sample folder is the repo's, not this session's
    has(headingLine('this session', 58))
    expect(await paButtonText(ui, 'pa:card')).toBe('▾ Project agents · luneterm')
    // `? 1 question`, then `<k> of <max> open`: the cap counts every record on the machine that orch opened and has not closed
    has('? 1 question  4 of 6 open')
    // alerts, newest first
    has(dividerLine('Alerts', undefined, ROOM))
    has('? lunepack-rs asked a question · 2m')
    has('✓ lune-rs closed after being idle · 1h 0m')
    // the open check of this session
    has(dividerLine('Clash checks', undefined, ROOM))
    expect(lines.some(l => /^[⠋⠙⠹⠸⠼⠴⠦⠧⠇⠏] Waiting: merge main in luneterm$/.test(l))).toBe(true)
    has('asked lunestats if it is changing those files · 1m')
    // one section per repo, by repo dir; a child nests under its owner
    for (const title of ['lunestats', 'luneui-rs']) has(dividerLine(title, undefined, ROOM))
    has('dark-glass')
    has('idle 12m')
    has('opened by this session · closes in 18m')
    has('tab-labels')
    has('working 4m')
    has('opened by this session · waiting on pub…') // clipped at 60 columns: the buttons keep their room
    has('└ ')
    has('lunepack-rs · publish-fix')
    has('question 2m')
    has('Push 2 commits to origin/main?')
    has('opened by tab-labels')
    has('weekly-report')
    has('idle 5m')
    has('yours, adopted · closes in 25m')
    // buttons, with their keys
    expect(await paButtonText(ui, `pa:open:${paAid(3)}`)).toBe('open')
    expect(await paButtonText(ui, `pa:stop:${paAid(3)}`)).toBe('stop')
    expect(await paButtonText(ui, `pa:open:${paAid(2)}`)).toBe('answer in tab')
    expect(await paButtonText(ui, `pa:stop:${paAid(2)}`)).toBe('stop')
    expect(await paButtonText(ui, `pa:open:${paAid(4)}`)).toBe('open')
    expect(await paButtonText(ui, `pa:release:${paAid(4)}`)).toBe('release')
    expect(await ui.find({ type: 'Button', key: `pa:stop:${paAid(4)}` })).toBeUndefined()
    // the user's own sessions: this session's own entry is left out; a chain's session has a reason and no adopt
    has(dividerLine('Your sessions, not managed', undefined, ROOM))
    has('lunecrypto')
    has('opened by you')
    expect(await paButtonText(ui, `pa:adopt:${paUid(77)}`)).toBe('adopt')
    has("part of an agent's chain")
    expect(await ui.find({ type: 'Button', key: `pa:adopt:${paUid(78)}` })).toBeUndefined()
    expect(await ui.find({ type: 'Button', key: `pa:adopt:${PA_ME}` })).toBeUndefined()
    expect(lines).not.toContain('this session')
    // closed, with its reason and a start button
    has(dividerLine('Closed', undefined, ROOM))
    has('lune-rs · glyph-cache')
    has('closed 1h 0m ago')
    has('did not open: no tab; a tab may still be open')
    expect(await paButtonText(ui, `pa:start:${paAid(5)}`)).toBe('start')
    // add: folded
    has(dividerLine('Add', undefined, ROOM))
    expect(await paButtonText(ui, 'pa:add')).toBe('▸ Start another project')
    expect(await ui.find({ type: 'Input', key: 'pa:path' })).toBeUndefined()
    // dividers come in the mockup's order
    const order = ['Alerts', 'Clash checks', 'lunestats', 'luneui-rs', 'Your sessions, not managed', 'Closed', 'Add'].map(t => lines.indexOf(dividerLine(t, undefined, ROOM)))
    expect(order.every((at, i) => at >= 0 && (i === 0 || at > order[i - 1]!))).toBe(true)
    await ui.unmount()
  }
  // nothing but reads ran for the drawing
  const verbs = new Set(paneRuns(w).map(a => a[1]))
  expect([...verbs].sort()).toEqual(['check', 'gate', 'get', 'list', 'poll'].sort())
})

test('the card: the title folds it to one line, and unfolds it', async ($, on) => {
  const { clock } = cardWorld(on)
  await start($, clock)
  const ui = await $.ui.mount({ ...PANE, surface: 'terminal' })
  await ui.press({ key: 'pa:card' })
  expect(await paButtonText(ui, 'pa:card')).toBe('▸ Project agents')
  const lines = await textsOf(ui)
  // one working agent, one question; the spinner glyph leads
  expect(lines.some(l => /^[⠋⠙⠹⠸⠼⠴⠦⠧⠇⠏] 1 working$/.test(l))).toBe(true)
  expect(lines).toContain('? 1 question')
  expect(lines).not.toContain(dividerLine('Alerts', undefined, ROOM))
  expect(await ui.find({ type: 'Button', key: `pa:stop:${paAid(3)}` })).toBeUndefined()
  await ui.press({ key: 'pa:card' })
  expect(await paButtonText(ui, 'pa:card')).toBe('▾ Project agents · luneterm')
  expect(await ui.find({ type: 'Button', key: `pa:stop:${paAid(3)}` })).toBeDefined()
  await ui.unmount()
})

test('the card: Add opens to the suggestions and a typed path (no input on mobile)', async ($, on) => {
  const { clock } = cardWorld(on)
  await start($, clock)
  const ui = await $.ui.mount({ ...PANE, surface: 'desktop' })
  await ui.press({ key: 'pa:add' })
  expect(await paButtonText(ui, 'pa:add')).toBe('▾ Start another project')
  expect(await paTexts(ui)).toContain('browser-app')
  expect(await paButtonText(ui, 'pa:add:0')).toBe('start')
  expect((await ui.find({ type: 'Input', key: 'pa:path' }))?.props.placeholder).toBe('Or type a folder path…')
  await ui.unmount()
  // the open state is kept in the pane's atom: the mobile pane draws it open too, without the input it has no table for
  const mobile = await $.ui.mount({ ...PANE, surface: 'mobile' })
  expect(await paTexts(mobile)).toContain('browser-app')
  expect(await mobile.find({ type: 'Input', key: 'pa:path' })).toBeUndefined()
  await mobile.unmount()
})

test('the card: with a task of this session, the card follows its cards under the same heading', async ($, on) => {
  const { w, clock } = cardWorld(on)
  w.result = { exitCode: 0, stdout: JSON.stringify({ schema: 1, generated: '2026-10-29T10:30Z', cwd: '/proj', tasks: [{ ...PROGRAM, this_session: true }, OTHER] }), stderr: '' }
  await start($, clock)
  const ui = await $.ui.mount({ ...PANE, surface: 'terminal' })
  const keys = (await ui.findAll({ type: 'Button' })).map(b => b.key)
  expect(keys.indexOf('task:app/build')).toBeGreaterThanOrEqual(0)
  expect(keys.indexOf('pa:card')).toBeGreaterThan(keys.indexOf('task:app/build'))
  const lines = await textsOf(ui)
  expect(lines.filter(l => l === headingLine('this session', 58))).toHaveLength(1)
  // the card does not depend on the scope button
  await ui.press({ key: 'scope' })
  expect(await paButtonText(ui, 'pa:card')).toBe('▾ Project agents · luneterm')
  await ui.unmount()
})

const cardTexts = async ($: Engine, surface: 'terminal' | 'desktop' = 'terminal') => {
  const ui = await $.ui.mount({ ...PANE, surface })
  const out = await paTexts(ui)
  await ui.unmount()
  return out
}

test('the card, gate off by setting: folded line, one line when opened, and only the gate runs', async ($, on) => {
  const { w, clock } = paWorld(on)
  w.pa!.gate = paGate('off', 'setting')
  await start($, clock)
  await clock.advance(8000)
  const ui = await $.ui.mount({ ...PANE, surface: 'terminal' })
  expect(await paButtonText(ui, 'pa:off')).toBe('▸ Project agents')
  expect(await paTexts(ui)).toContain('off in orch settings')
  expect(await paTexts(ui)).not.toContain('Project agents are off')
  await ui.press({ key: 'pa:off' })
  expect(await paButtonText(ui, 'pa:off')).toBe('▾ Project agents')
  expect((await textsOf(ui)).filter(l => l.startsWith('Project agents are off')))
    .toEqual(['Project agents are off. Turn them on in More › Project agents, or run orch setting set project_agents auto.'])
  expect(await ui.find({ type: 'Button', key: 'pa:card' })).toBeUndefined()
  expect(w.paRuns.every(a => startsWith(a, 'project-agents', 'gate'))).toBe(true)
  // the setting turns on in the world: the next tick draws the open card
  w.pa!.gate = paGate('auto')
  await clock.advance(8000)
  expect(await paButtonText(ui, 'pa:card')).toBe('▾ Project agents · proj')
  expect(await ui.find({ type: 'Button', key: 'pa:off' })).toBeUndefined()
  expect(readsOf(w)).toMatchObject({ list: 1, poll: 1, checks: 1 })
  await ui.unmount()
})

test('the card, no terminal: folded `needs Luneterm`, opened it says why with the gate\'s detail', async ($, on) => {
  const { w, clock } = paWorld(on)
  w.pa!.gate = paGate('off', 'no-terminal')
  await start($, clock)
  const ui = await $.ui.mount({ ...PANE, surface: 'terminal' })
  expect(await paButtonText(ui, 'pa:noterm')).toBe('▸ Project agents')
  expect(await paTexts(ui)).toContain('needs Luneterm')
  expect(await paTexts(ui)).not.toContain('This session runs in another terminal')
  await ui.press({ key: 'pa:noterm' })
  const lines = await textsOf(ui)
  expect(lines).toContain('Needs Luneterm. This session runs in another terminal.')
  expect(lines).toContain('LUNETERM_BIN is not set')
  await ui.unmount()
})

const NO_CARD: [string, (w: World) => void][] = [
  ['fails', w => { w.pa!.gate = { exitCode: 1, stdout: '', stderr: 'orch: broken' } }],
  ['is not JSON', w => { w.pa!.gate = paOk('not json') }],
  ['has a bad value', w => { w.pa!.gate = paOk({ v: 1, value: 'sometimes' }) }],
]
for (const [what, make] of NO_CARD) {
  test(`the card is not drawn when the gate ${what}`, async ($, on) => {
    const { w, clock } = paWorld(on)
    make(w)
    await start($, clock)
    await clock.advance(8000)
    expect(await cardTexts($)).not.toContain('Project agents')
  })
}

test('the card is not drawn without a session id', async ($, on) => {
  const { clock } = paWorld(on, null)
  await start($, clock)
  expect(await cardTexts($)).not.toContain('Project agents')
})

test('the card: sessions unknown, unreadable records, and a list that cannot be read', async ($, on) => {
  const { w, clock } = paWorld(on)
  w.pa!.list = paList([paRec(1, { task: 'tab-labels', state: 'working' })], { unmanaged: null, unreadable: ['a.json', 'b.json'] })
  await start($, clock)
  let lines = await cardTexts($)
  expect(lines).toContain("Claude Code's session files cannot be read")
  expect(lines).toContain('2 agent records cannot be read')
  w.pa!.list = { exitCode: 1, stdout: '', stderr: 'orch: store unreadable' }
  await clock.advance(8000)
  lines = await cardTexts($)
  expect(lines).toContain('could not read agents: orch: store unreadable')
  expect(lines).toContain('tab-labels') // the last good list stays
})

test('the card: text from other sessions is drawn without control characters', async ($, on) => {
  const { w, clock } = paWorld(on)
  w.pa!.list = paList(
    [paRec(1, { task: 'asks', repo_root: '/home/u/re\x1b[31mpo', state: 'question', question: { kind: 'x', text: 'run \x1b[2Jrm‮ now?' } })],
    { unmanaged: [{ session_id: paUid(88), name: 'ev\x07il⁦ name', cwd: '/home/u/x' }] },
  )
  w.pa!.poll = paOk({ inbox: [], held: [], notices: [{ seq: 1, name: 'ba\x1bd', text: 'x', kind: 'question', at: paAgo(1) }] })
  await start($, clock)
  const out = await cardTexts($)
  expect(out).toContain('run [2Jrm now?')
  expect(out).toContain('evil name')
  expect(out).toContain('bad asked a question · 1m')
  expect(out).toContain(dividerLine('re[31mpo', undefined, ROOM)) // the repo's divider keeps its text without the escape byte
  // eslint-disable-next-line no-control-regex
  expect(/[\x00-\x08\x0b-\x1f\x7f‪-‮⁦-⁩]/.test(out.replace(/\n/g, ''))).toBe(false)
})

test('the card: a project agent shows the task agents of the task it drives', async ($, on) => {
  const { w, clock } = paWorld(on)
  const agent = paRec(1, { task: 'tab-labels', repo_root: '/home/u/luneui-rs', state: 'working' })
  w.pa!.list = paList([agent])
  // a task of another folder, driven by that agent's session: it is not in the pane's scope, only under the agent
  const driven = { ...PROGRAM, id: 'luneui/labels', slug: 'labels', in_cwd: false, this_session: false, driver: agent.session_id }
  w.result = { exitCode: 0, stdout: JSON.stringify({ schema: 1, generated: '2026-10-29T10:30Z', cwd: '/proj', tasks: [driven] }), stderr: '' }
  await start($, clock)
  const ui = await $.ui.mount({ ...PANE, surface: 'terminal' })
  const lines = await textsOf(ui)
  expect(lines.some(l => /^[⠋⠙⠹⠸⠼⠴⠦⠧⠇⠏] implementer$/.test(l))).toBe(true)
  expect(lines).toContain('sonnet/high')
  expect(lines).toContain('  steps 2 · running 12m')
  // a task driven by nobody the card shows leaves it out
  await ui.unmount()
  w.result = { exitCode: 0, stdout: JSON.stringify({ schema: 1, generated: '2026-10-29T10:30Z', cwd: '/proj', tasks: [{ ...driven, driver: paUid(99) }] }), stderr: '' }
  await clock.advance(8000)
  expect(await cardTexts($)).not.toContain('sonnet/high')
})

for (const [columns, W] of [[60, 24], [160, 24], [36, 18]] as const) {
  test(`the card: a nested running role with pct 40 draws its bar in the row's width (${columns} columns)`, async ($, on) => {
    const { w, clock } = paWorld(on)
    const agent = paRec(1, { task: 'tab-labels', repo_root: '/home/u/luneui-rs', state: 'working' })
    w.pa!.list = paList([agent])
    const driven = { ...withRoles({ role: 'implementer', pct: 40 }, { role: 'planner' }), id: 'luneui/labels', slug: 'labels', in_cwd: false, this_session: false, driver: agent.session_id }
    w.result = { exitCode: 0, stdout: JSON.stringify({ schema: 1, generated: '2026-10-29T10:30Z', cwd: '/proj', tasks: [driven] }), stderr: '' }
    await start($, clock)
    for (const surface of ['terminal', 'desktop'] as const) {
      const ui = await $.ui.mount(PANE_AT(columns, surface))
      // the card holds columns - 4; its rows are 2 narrower (inner), the detail indent is 2 and the nested block 2 more
      const avail = columns - 4 - 2 - 2 - 2
      expect(nestedBarW(avail)).toBe(W)
      const rows = await barRows(ui)
      expect(rows).toEqual([`  ${'█'.repeat(barCells(40, W))}${'░'.repeat(W - barCells(40, W))}  ${agentPctTail(40)}`])
      expect(rows[0]!.length).toBeLessThanOrEqual(avail)
      expect((await textsOf(ui)).filter(t => /implementer|planner|steps 2|sonnet|[█░]/.test(t) && t.length > avail)).toEqual([])
      await ui.unmount()
    }
  })
}

test('the card: its spinner turns while an agent works, and stops when none does', async ($, on) => {
  const { w, clock } = paWorld(on)
  w.pa!.list = paList([paRec(1, { task: 'tab-labels', state: 'working' })])
  w.result = { exitCode: 0, stdout: JSON.stringify({ schema: 1, generated: '2026-10-29T10:30Z', cwd: '/proj', tasks: [] }), stderr: '' } // no task runs: only the card can turn the frame
  await start($, clock)
  const ui = await $.ui.mount({ ...PANE, surface: 'terminal' })
  const glyph = async () => (await textsOf(ui)).find(l => /^[⠋⠙⠹⠸⠼⠴⠦⠧⠇⠏]$/.test(l))
  const first = await glyph()
  await clock.advance(120)
  expect(await glyph()).not.toBe(first)
  w.pa!.list = paList([paRec(1, { task: 'tab-labels', state: 'idle' })])
  await clock.advance(8000)
  const still = await glyph()
  await clock.advance(360)
  expect(await glyph()).toBe(still)
  await ui.unmount()
})

// -- the Project agents card: its actions and C5's route (M5 step 4) ------------------------------------------------

const CK = 'ck-0000000000a1'
const MY_REPO_ROOT = '/home/u/luneui-rs'
const OK: Ran = { exitCode: 0, stdout: '', stderr: '' }
const refused = (stderr: string, exitCode = 2): Ran => ({ exitCode, stdout: '', stderr })
// The CLI's own refusals (project_agents.py `_need_check`, close; pa_store.UNKNOWN_MODE_MESSAGE).
const NEED = (repo: string, action: string, flag: string, value: string) =>
  refused(`orch: this needs a clear clash check: run \`orch project-agents check ask ${repo} --for ${action} ${flag} ${value} --json\`, then pass --check <id>\n`)
const BUSY = (id: string, below: string) => refused(`orch: ${id} has busy agents below it: ${below}\n`)
const UNKNOWN_MODE = refused("orch: this session's permission mode is not known to orch yet (orch learns it from its hooked tool calls); nothing was sent\n")

function ckRec(state: 'open' | 'clear' | 'clash', fields: PaRaw = {}): PaRaw {
  return {
    v: 1, id: CK, by: PA_ME, repo: MY_REPO_ROOT, action: 'stop', target: { agent: paAid(3) }, asked: [{ session_id: paUid(55), reply: null }],
    affected: [{ kind: 'session', id: paUid(55), name: 'lunestats', why: 'edits the same files', ask: paUid(55) }], unknown: [], blockers: [],
    state, created: paAgo(0), decided_at: state === 'open' ? null : paAgo(0), overridden_at: null, overridden_by: null, ...fields,
  }
}
const setChecks = (w: World, ...recs: PaRaw[]) => { w.pa!.checks = paOk({ v: 1, unreadable: [], checks: recs }) }

const READ_VERBS = ['gate', 'list', 'poll']
// What the pane ran besides its reads, as `<verb> <args…>` (after `project-agents`).
const acts = (w: World) => paneRuns(w).filter(a => a[0] === 'project-agents' && !READ_VERBS.includes(a[1]!) && !(a[1] === 'check' && a[2] === 'list')).map(a => a.slice(1))
const hasOverride = (w: World) => w.paRuns.some(a => a.includes('override'))
const askStop = (n: number, repo: string) => ['check', 'ask', repo, '--for', 'stop', '--agent', paAid(n), '--caller', PA_ME, '--no-result', '--json']

// The mockup's world with an empty check list and a session whose permission mode is known; the pane is mounted and the runs cleared.
async function actPane($: Engine, on: On) {
  const { w, clock } = cardWorld(on)
  setChecks(w)
  w.pa!.poll = paOk({ ...JSON.parse(w.pa!.poll.stdout), mode: 'default' })
  await start($, clock)
  const h = { ui: await $.ui.mount({ ...PANE, surface: 'terminal' }) }
  w.paRuns.length = 0
  const press = async (key: string) => { await h.ui.press({ key }); await clock.settle() }
  const tick = async () => { await clock.advance(8000); await clock.settle() }
  const texts = () => textsOf(h.ui)
  return { w, clock, h, press, tick, texts }
}

test('actions: a stop of an idle agent runs only close, and clears its line', async ($, on) => {
  const { w, h, press, texts } = await actPane($, on)
  w.paDo = a => (a[1] === 'close' ? OK : refused('orch: no answer'))
  await press(`pa:stop:${paAid(3)}`)
  expect(acts(w)).toEqual([['close', paAid(3)]])
  expect(await texts()).not.toContain('working…')
  await h.ui.unmount()
})

test('actions: open runs focus, release runs release --all (adopted only), start runs open with the task', async ($, on) => {
  const { w, h, press } = await actPane($, on)
  w.paDo = () => OK
  await press(`pa:open:${paAid(3)}`)
  await press(`pa:release:${paAid(4)}`)
  await press(`pa:start:${paAid(5)}`)
  expect(acts(w)).toEqual([
    ['focus', paAid(3)], ['release', paAid(4), '--all'], ['open', '/home/u/lune-rs', '--task', 'glyph-cache', '--caller', PA_ME],
  ])
  await h.ui.unmount()
})

test('actions: a busy stop is refused, asks a check, and runs close with it when the check is clear', async ($, on) => {
  const { w, h, press, texts } = await actPane($, on)
  w.paDo = a => {
    if (a[1] === 'close' && !a.includes('--check')) return NEED(MY_REPO_ROOT, 'stop', '--agent', paAid(3))
    if (a[1] === 'check' && a[2] === 'ask') {
      setChecks(w, ckRec('clear'))
      return paOk(ckRec('clear'))
    }
    return a[1] === 'close' ? OK : refused('orch: no answer')
  }
  await press(`pa:stop:${paAid(3)}`)
  expect(acts(w)).toEqual([['close', paAid(3)], askStop(3, MY_REPO_ROOT), ['close', paAid(3), '--check', CK]])
  expect(hasOverride(w)).toBe(false)
  expect(await texts()).not.toContain('working…')
  await h.ui.unmount()
})

test('actions: busy agents below -> confirm -> a forced stop -> its check waits, then runs once when clear', async ($, on) => {
  const { w, h, press, tick, texts } = await actPane($, on)
  const tab = paAid(1)
  w.paDo = a => {
    const verb = a.slice(1)
    if (verb[0] === 'close' && !verb.includes('--force')) return BUSY(tab, paAid(2))
    if (verb[0] === 'close' && !verb.includes('--check')) return NEED(MY_REPO_ROOT, 'stop', '--agent', tab)
    if (verb[0] === 'check' && verb[1] === 'ask') {
      setChecks(w, ckRec('open', { target: { agent: tab } }))
      return paOk(ckRec('open', { target: { agent: tab } }))
    }
    return verb[0] === 'close' ? OK : refused('orch: no answer')
  }
  await press(`pa:stop:${tab}`)
  expect(acts(w)).toEqual([['close', tab]])
  expect(await texts()).toContain('publish-fix, opened by it, is still busy and keeps running. Stop tab-labels anyway?')
  expect((await h.ui.find({ type: 'Button', key: 'pa:force' }))?.text).toBe('Stop tab-labels')
  expect((await h.ui.find({ type: 'Button', key: 'pa:keep' }))?.text).toBe('Keep running')
  await press('pa:force')
  expect(acts(w)).toEqual([['close', tab], ['close', tab, '--force'], askStop(1, MY_REPO_ROOT)])
  expect((await texts()).some(l => /^[⠋⠙⠹⠸⠼⠴⠦⠧⠇⠏] Waiting: stop tab-labels$/.test(l))).toBe(true)
  expect((await h.ui.find({ type: 'Button', key: `pa:go:${CK}` }))?.text).toBe('Go ahead anyway')
  // ticks with the check still open run nothing
  for (let i = 0; i < 3; i++) await tick()
  expect(acts(w)).toHaveLength(3)
  // the check turns clear: the next tick runs the verb with it, once
  setChecks(w, ckRec('clear', { target: { agent: tab } }))
  await tick()
  expect(acts(w)).toEqual([['close', tab], ['close', tab, '--force'], askStop(1, MY_REPO_ROOT), ['close', tab, '--force', '--check', CK]])
  await tick()
  await tick()
  expect(acts(w)).toHaveLength(4)
  expect(hasOverride(w)).toBe(false)
  await h.ui.unmount()
})

test('actions: Keep running drops the confirm and runs nothing', async ($, on) => {
  const { w, h, press, texts } = await actPane($, on)
  w.paDo = a => (a[1] === 'close' ? BUSY(paAid(1), paAid(2)) : OK)
  await press(`pa:stop:${paAid(1)}`)
  await press('pa:keep')
  expect(acts(w)).toEqual([['close', paAid(1)]])
  expect((await texts()).some(l => l.includes('anyway?'))).toBe(false)
  // and the next press runs
  await press(`pa:open:${paAid(3)}`)
  expect(acts(w)).toHaveLength(2)
  await h.ui.unmount()
})

// A pending stop of the dark-glass agent whose check came back `clash`: the world for the override tests.
async function clashPane($: Engine, on: On, reply: 'ok' | 'wait' | null = null) {
  const r = await actPane($, on)
  const { w } = r
  const rec = () => ckRec('clash', { asked: [{ session_id: paUid(55), reply }] })
  w.paDo = a => {
    const verb = a.slice(1)
    if (verb[0] === 'close' && !verb.includes('--check')) return NEED(MY_REPO_ROOT, 'stop', '--agent', paAid(3))
    if (verb[0] === 'check' && verb[1] === 'ask') {
      setChecks(w, rec())
      return paOk(rec())
    }
    if (verb[0] === 'check' && verb[1] === 'override') return paOk({ id: CK, state: 'clash', overridden_at: paAgo(0) })
    return verb[0] === 'close' ? OK : refused('orch: no answer')
  }
  await r.press(`pa:stop:${paAid(3)}`)
  return { ...r, rec }
}

test('actions: a clash shows its facts, and Cancel drops the action and runs nothing', async ($, on) => {
  const { w, h, press, tick, texts } = await clashPane($, on, 'wait')
  expect(acts(w)).toEqual([['close', paAid(3)], askStop(3, MY_REPO_ROOT)])
  const lines = await texts()
  expect(lines).toContain('Clash: stop dark-glass')
  expect(lines).toContain('affected: lunestats — edits the same files')
  expect(lines).toContain('lunestats said wait')
  expect(lines).toContain('clash found (see Clash checks)')
  expect((await h.ui.find({ type: 'Button', key: `pa:cancel:${CK}` }))?.text).toBe('Cancel')
  await press(`pa:cancel:${CK}`)
  await tick()
  expect(acts(w)).toHaveLength(2)
  expect(hasOverride(w)).toBe(false)
  expect(await h.ui.find({ type: 'Button', key: `pa:go:${CK}` })).toBeUndefined()
  await press(`pa:open:${paAid(3)}`) // not held off by the dropped action
  expect(acts(w)).toHaveLength(3)
  await h.ui.unmount()
})

// The person is away for 15 minutes: the pane stays open and is polled (every 8 s), but is not drawn, and is drawn again on return.
// Drawn throughout, the 7,500 spinner frames (120 ms) on the way would each be a full redraw: ~25 s of a 30 s budget, so a loaded
// machine timed it out. Not drawn, the test takes ~4 s alone, so it carries SLOW_TEST_MS (fixtures/budget.ts).
test('actions: a clash older than ten minutes still offers Go ahead anyway and Cancel; after Cancel another press runs', { timeoutMs: SLOW_TEST_MS }, async ($, on) => {
  const { w, clock, h, press, tick, texts } = await clashPane($, on, 'wait')
  const read = readsOf(w).checks
  await h.ui.unmount()
  await clock.advance(15 * 60000)
  expect(readsOf(w).checks - read).toBeGreaterThanOrEqual(112) // every 8 s poll still ran, and read the checks, while not drawn
  h.ui = await $.ui.mount({ ...PANE, surface: 'terminal' })
  await tick()
  expect((await texts()).includes('Clash: stop dark-glass')).toBe(true)
  expect((await h.ui.find({ type: 'Button', key: `pa:go:${CK}` }))?.text).toBe('Go ahead anyway')
  expect((await h.ui.find({ type: 'Button', key: `pa:cancel:${CK}` }))?.text).toBe('Cancel')
  expect(hasOverride(w)).toBe(false)
  await press(`pa:open:${paAid(3)}`) // held off while the action waits
  expect(acts(w)).toHaveLength(2)
  await press(`pa:cancel:${CK}`)
  await tick()
  expect(await h.ui.find({ type: 'Button', key: `pa:go:${CK}` })).toBeUndefined()
  expect((await texts()).includes('Clash: stop dark-glass')).toBe(false) // another check is cut at ten minutes as before
  await press(`pa:open:${paAid(3)}`)
  expect(acts(w)).toHaveLength(3)
  await h.ui.unmount()
})

test('actions: a pending action whose row is no longer drawn shows its buttons under the header', async ($, on) => {
  const { w, h, press, tick, texts } = await actPane($, on)
  const tab = paAid(1)
  w.paDo = a => {
    const verb = a.slice(1)
    if (verb[0] === 'close' && !verb.includes('--force')) return BUSY(tab, paAid(2))
    return verb[0] === 'close' ? OK : refused('orch: no answer')
  }
  await press(`pa:stop:${tab}`)
  expect((await h.ui.find({ type: 'Button', key: 'pa:force' }))?.text).toBe('Stop tab-labels')
  // the record is forgotten by another session: its row is gone, the confirm is still drawn
  const list = JSON.parse(w.pa!.list.stdout)
  list.agents = list.agents.filter((x: { id: string }) => x.id !== tab)
  w.pa!.list = paOk(list)
  await tick()
  expect((await texts()).some(l => l.includes('anyway?'))).toBe(true)
  expect((await h.ui.find({ type: 'Button', key: 'pa:keep' }))?.text).toBe('Keep running')
  await press('pa:keep')
  expect(await h.ui.find({ type: 'Button', key: 'pa:keep' })).toBeUndefined()
  await press(`pa:open:${paAid(3)}`)
  expect(acts(w)).toHaveLength(2)
  await h.ui.unmount()
})

test('actions: only the press overrides (R1): nothing else runs `check override`; the press runs one, then the verb', async ($, on) => {
  const { w, clock, h, press, tick } = await clashPane($, on, null)
  const quiet = async (what: string) => {
    await clock.settle()
    expect(hasOverride(w), what).toBe(false)
    expect(acts(w).map(a => a.join(' ')), what).toEqual([`close ${paAid(3)}`, askStop(3, MY_REPO_ROOT).join(' ')])
  }
  // 10 poll ticks
  for (let i = 0; i < 10; i++) await tick()
  await quiet('ticks')
  // a redraw
  await h.ui.unmount()
  h.ui = await $.ui.mount({ ...PANE, surface: 'terminal' })
  await quiet('redraw')
  expect((await h.ui.find({ type: 'Button', key: `pa:go:${CK}` }))?.text).toBe('Go ahead anyway')
  // a finished turn
  await $.turn.complete({ answer: '', durationMs: 1, isAborted: false, turnId: 't1', reason: 'answer' })
  await quiet('turn end')
  // /orch:pane again
  await $.command.run({ command: 'orch:pane' })
  await quiet('/orch:pane')
  // a check-result message, a check notice and a held entry in the poll
  w.pa!.poll = paOk({
    mode: 'default',
    inbox: [{ seq: 1, kind: 'check-result', text: `check ${CK} is clear`, from: { session_id: paUid(55), agent_id: null, name: 'lunestats' } }],
    notices: [{ seq: 5, name: 'lunestats', text: `check ${CK} was answered`, kind: 'check', at: paAgo(0) }],
    held: [{ seq: 2, from: { name: 'lunestats' }, reason: 'class-unknown' }],
  })
  await tick()
  await quiet('poll with a check-result, a notice and a held entry')
  // the asked session's reply changes to ok, the check stays clash
  setChecks(w, ckRec('clash', { asked: [{ session_id: paUid(55), reply: 'ok' }] }))
  await tick()
  await quiet('a reply of ok')
  // the model's own tool
  await $.tool.call({ tool: COMPACT_TOOL_FULL })
  await $.turn.complete({ answer: '', durationMs: 1, isAborted: false, turnId: 't2', reason: 'answer' })
  await quiet('compact_when_idle')
  // the press: one override, then the verb with the check
  await press(`pa:go:${CK}`)
  expect(acts(w)).toEqual([['close', paAid(3)], askStop(3, MY_REPO_ROOT), ['check', 'override', CK, '--caller', PA_ME], ['close', paAid(3), '--check', CK]])
  expect(w.paRuns.filter(a => a.includes('override'))).toHaveLength(1)
  expect(await h.ui.find({ type: 'Button', key: `pa:go:${CK}` })).toBeUndefined()
  await tick()
  expect(w.paRuns.filter(a => a.includes('override'))).toHaveLength(1)
  await h.ui.unmount()
})

test('actions: a check another session overrode counts as clear: the verb runs with it, and no override of the pane', async ($, on) => {
  const { w, h, tick } = await clashPane($, on, null)
  setChecks(w, ckRec('clash', { overridden_at: paAgo(0), overridden_by: PA_OTHER }))
  await tick()
  expect(acts(w)).toEqual([['close', paAid(3)], askStop(3, MY_REPO_ROOT), ['close', paAid(3), '--check', CK]])
  expect(hasOverride(w)).toBe(false)
  await h.ui.unmount()
})

test('actions: an override answered `is clear: nothing to override` goes on to the verb', async ($, on) => {
  const { w, h, press } = await clashPane($, on, null)
  const base = w.paDo!
  w.paDo = a => (a[2] === 'override' ? refused(`orch: check ${CK} is clear: nothing to override\n`) : base(a))
  await press(`pa:go:${CK}`)
  expect(acts(w).map(a => a.join(' '))).toEqual([
    `close ${paAid(3)}`, askStop(3, MY_REPO_ROOT).join(' '), `check override ${CK} --caller ${PA_ME}`, `close ${paAid(3)} --check ${CK}`,
  ])
  await h.ui.unmount()
})

test('actions: another refusal of the override shows its line and the verb does not run', async ($, on) => {
  const { w, h, press, texts } = await clashPane($, on, null)
  const base = w.paDo!
  w.paDo = a => (a[2] === 'override' ? refused(`orch: check ${CK} is not a readable check\n`) : base(a))
  await press(`pa:go:${CK}`)
  expect(acts(w).at(-1)).toEqual(['check', 'override', CK, '--caller', PA_ME])
  expect(await texts()).toContain(`check ${CK} is not a readable check`)
  await h.ui.unmount()
})

test('actions: a check that is gone from `check list` ends the action', async ($, on) => {
  const { w, h, tick, texts } = await clashPane($, on, null)
  setChecks(w)
  await tick()
  expect(await texts()).toContain('the check is gone; ask again')
  expect(acts(w)).toHaveLength(2)
  expect(await h.ui.find({ type: 'Button', key: `pa:go:${CK}` })).toBeUndefined()
  await h.ui.unmount()
})

test('actions: two ticks that see a clear check run the verb once, also while it is slow', async ($, on) => {
  const { w, h, tick } = await actPane($, on)
  let release: (r: Ran) => void = () => {}
  const slow = new Promise<Ran>(resolve => { release = resolve })
  w.paDo = a => {
    const verb = a.slice(1)
    if (verb[0] === 'close' && verb.includes('--check')) return slow
    if (verb[0] === 'close') return NEED(MY_REPO_ROOT, 'stop', '--agent', paAid(3))
    setChecks(w, ckRec('open'))
    return paOk(ckRec('open'))
  }
  await h.ui.press({ key: `pa:stop:${paAid(3)}` })
  setChecks(w, ckRec('clear'))
  await tick()
  await tick()
  await tick()
  expect(acts(w).filter(a => a[0] === 'close' && a.includes('--check'))).toHaveLength(1)
  release(OK)
  await tick()
  expect(acts(w).filter(a => a[0] === 'close' && a.includes('--check'))).toHaveLength(1)
  await h.ui.unmount()
})

test('actions: a double press runs one close', async ($, on) => {
  const { w, clock, h } = await actPane($, on)
  let release: (r: Ran) => void = () => {}
  w.paDo = () => new Promise<Ran>(resolve => { release = resolve })
  const first = h.ui.press({ key: `pa:stop:${paAid(3)}` })
  await clock.settle()
  const second = h.ui.press({ key: `pa:stop:${paAid(3)}` })
  await clock.settle()
  release(OK)
  await Promise.all([first, second])
  await clock.settle()
  expect(acts(w)).toEqual([['close', paAid(3)]])
  await h.ui.unmount()
})

test('actions: adopt with no known permission mode says why and runs nothing', async ($, on) => {
  const { w, clock, h, texts } = await actPane($, on)
  w.pa!.poll = paOk({ inbox: [], notices: [], held: [] })
  await clock.advance(8000)
  await clock.settle()
  w.paDo = () => OK
  await h.ui.press({ key: `pa:adopt:${paUid(77)}` })
  await clock.settle()
  expect(await texts()).toContain("this session's permission mode is not known to orch yet (it learns it from your first tool call here); adopt it after that")
  expect(acts(w)).toEqual([])
  await h.ui.unmount()
})

test('actions: adopt -> refused for a check -> ask -> adopt with the check; a refusal after the check is shown', async ($, on) => {
  const { w, h, press, texts } = await actPane($, on)
  const sid = paUid(77)
  w.paDo = a => {
    const verb = a.slice(1)
    if (verb[0] === 'adopt' && !verb.includes('--check')) return NEED('/home/u/lunecrypto', 'adopt', '--session', sid)
    if (verb[0] === 'check' && verb[1] === 'ask') return paOk(ckRec('clear', { action: 'adopt', target: { session: sid }, repo: '/home/u/lunecrypto' }))
    return UNKNOWN_MODE
  }
  await press(`pa:adopt:${sid}`)
  expect(acts(w)).toEqual([
    ['adopt', sid, '--caller', PA_ME],
    ['check', 'ask', '/home/u/lunecrypto', '--for', 'adopt', '--session', sid, '--caller', PA_ME, '--no-result', '--json'],
    ['adopt', sid, '--caller', PA_ME, '--check', CK],
  ])
  expect(await texts()).toContain("this session's permission mode is not known to orch yet (orch learns it from its hooked tool calls); nothing was sent")
  await h.ui.unmount()
})

test('actions: an adopt that goes through runs once and the row line is gone', async ($, on) => {
  const { w, h, press, texts } = await actPane($, on)
  w.paDo = () => OK
  await press(`pa:adopt:${paUid(77)}`)
  expect(acts(w)).toEqual([['adopt', paUid(77), '--caller', PA_ME]])
  expect(await texts()).not.toContain('working…')
  await h.ui.unmount()
})

test('actions: the limit (exit 3) shows the CLI\'s own line under the row', async ($, on) => {
  const { w, h, press, texts } = await actPane($, on)
  w.paDo = () => refused('orch: project agent limit reached (6/6): pa-000000000001, pa-000000000002\n', 3)
  await press(`pa:start:${paAid(5)}`)
  expect(await texts()).toContain('project agent limit reached (6/6): pa-000000000001, pa-000000000002')
  expect(acts(w)).toEqual([['open', '/home/u/lune-rs', '--task', 'glyph-cache', '--caller', PA_ME]])
  await h.ui.unmount()
})

const UNMANAGED_HERE = JSON.stringify({ unmanaged: [{ session_id: paUid(90), name: 'old session', cwd: '/home/u/lune-rs' }] })

test('actions: exit 4 offers Use it, Open a separate one and Not now', async ($, on) => {
  const { w, h, press, texts } = await actPane($, on)
  w.paDo = a => (a[1] === 'open' && !a.includes('--new') ? { exitCode: 4, stdout: UNMANAGED_HERE, stderr: '' } : OK)
  await press(`pa:start:${paAid(5)}`)
  expect(await texts()).toContain('You already have a session open in lune-rs')
  expect((await h.ui.find({ type: 'Button', key: 'pa:use' }))?.text).toBe('Use it')
  expect((await h.ui.find({ type: 'Button', key: 'pa:new' }))?.text).toBe('Open a separate one')
  expect((await h.ui.find({ type: 'Button', key: 'pa:notnow' }))?.text).toBe('Not now')
  // a separate one: the same open with --new
  await press('pa:new')
  expect(acts(w)).toEqual([
    ['open', '/home/u/lune-rs', '--task', 'glyph-cache', '--caller', PA_ME],
    ['open', '/home/u/lune-rs', '--task', 'glyph-cache', '--caller', PA_ME, '--new'],
  ])
  await h.ui.unmount()
})

test('actions: exit 4 -> Use it adopts that session with the task; Not now runs nothing', async ($, on) => {
  const { w, h, press } = await actPane($, on)
  w.paDo = a => (a[1] === 'open' ? { exitCode: 4, stdout: UNMANAGED_HERE, stderr: '' } : OK)
  await press(`pa:start:${paAid(5)}`)
  await press('pa:use')
  expect(acts(w)).toEqual([
    ['open', '/home/u/lune-rs', '--task', 'glyph-cache', '--caller', PA_ME],
    ['adopt', paUid(90), '--caller', PA_ME, '--task', 'glyph-cache'],
  ])
  w.paRuns.length = 0
  await press(`pa:start:${paAid(5)}`)
  await press('pa:notnow')
  expect(acts(w)).toEqual([['open', '/home/u/lune-rs', '--task', 'glyph-cache', '--caller', PA_ME]])
  expect(await h.ui.find({ type: 'Button', key: 'pa:use' })).toBeUndefined()
  await h.ui.unmount()
})

test('actions: an open that times out says it may still be opening', async ($, on) => {
  const { w, h, press, texts } = await actPane($, on)
  w.paDo = () => { throw new Error('timed out') }
  await press(`pa:start:${paAid(5)}`)
  expect(await texts()).toContain('may still be opening; it shows here once it does')
  expect(acts(w)).toHaveLength(1)
  await h.ui.unmount()
})

test('actions: a driver refusal sets the banner, the next success through ctl clears it', async ($, on) => {
  const { w, h, press, texts } = await actPane($, on)
  w.paDo = () => refused("orch: Luneterm's tab control is off: turn it on in Luneterm's settings\n")
  await press(`pa:open:${paAid(3)}`)
  expect(await texts()).toContain("Luneterm's tab control is off: nothing will be opened.")
  w.paDo = () => refused('orch: ctl tab focus: connection refused\n')
  await press(`pa:open:${paAid(3)}`)
  expect(await texts()).toContain('Luneterm is not answering: ctl tab focus: connection refused')
  w.paDo = () => OK
  await press(`pa:open:${paAid(3)}`)
  expect((await texts()).some(l => l.startsWith('Luneterm'))).toBe(false)
  await h.ui.unmount()
})

test('actions: Add runs open for a suggestion and for a typed path; a bad path runs nothing', async ($, on) => {
  const { w, h, press, texts } = await actPane($, on)
  w.paDo = () => OK
  await press('pa:add')
  await press('pa:add:0')
  for (const bad of ['-x', 'relative/path', '--new', '', '~x']) {
    await h.ui.input({ key: 'pa:path', text: bad })
    expect(await texts(), bad).toContain('Type an absolute folder path, or one that starts with ~/')
  }
  expect(acts(w)).toEqual([['open', '/home/u/browser-app', '--caller', PA_ME]])
  await h.ui.input({ key: 'pa:path', text: '/work/new-project' })
  await h.ui.input({ key: 'pa:path', text: '~/code/x' })
  expect(acts(w).slice(1)).toEqual([['open', '/work/new-project', '--caller', PA_ME], ['open', '/home/u/code/x', '--caller', PA_ME]])
  await h.ui.unmount()
})

test('actions: a forged id in list has no button and nothing runs for it', async ($, on) => {
  const { w, clock } = paWorld(on)
  w.pa!.list = paList([paRec(1, { id: '--force', task: 'forged' }), paRec(2, { task: 'real' })])
  w.paDo = () => OK
  await start($, clock)
  const ui = await $.ui.mount({ ...PANE, surface: 'terminal' })
  const keys = (await ui.findAll({ type: 'Button' })).map(b => b.key ?? '')
  expect(keys.some(k => k.includes('--force'))).toBe(false)
  expect(keys).toContain(`pa:stop:${paAid(2)}`)
  expect(acts(w)).toEqual([])
  await ui.unmount()
})

test('a snapshot an earlier version stored is declined', async ($, on) => {
  on('state.get', () => ({ value: { value: { tasks: [] }, version: 1 } }))
  const ui = await $.ui.mount({ ...PANE, surface: 'desktop' })
  expect((await ui.find({ type: 'Text', text: /Loading/ }))?.text).toBe('Loading…')
  await ui.unmount()
})

// -- pure logic (hooks/lib.ts) --------------------------------------------------------------------

const REAL_STEP = 'workspace (edition 2024, `resolver = "3"`, `members = ["crates/*", "services/*"]`, `[workspace.dependencies]` with exact versions, `[workspace.lints]` with `unsafe_code = "forbid"`, clippy pedantic off, `unwrap_used = "deny"` outside tests); toolchain `1.99.1` with rustfmt and clippy; `.gitignore` (`/target`, `/.testkit/`, `.DS_Store`); justfile recipes `ci`, `fmt`, `lint`, `test`, `test-unit`,…'
const REAL_GOAL = "- goal: Chrome extensions run in Luneium on a complete chrome.* API that Luneium builds itself, and LastPass, uBlock\n  Origin and uBO Lite work end to end. Page context menus (ROADMAP Next) come first, with room for extension items.\n- changed:\n  - rev 1: the user's D1 (own layer, complete API) and the acceptance tests;\n  - rev 2: the gate answers and the plan review, including the `LUNEIUM_EXTENSIONS` gate (D28);"

const widest = (lines: MdLine[]) => Math.max(...lines.map(l => lineText(l).length))

test('mdLite: bullets, keys, code and bold marks, nesting', () => {
  const [line, ...rest] = mdLite('- goal: build the app', 40)
  expect(rest).toHaveLength(0)
  expect(line?.lead).toBe('• ')
  expect(line?.runs).toEqual([{ text: 'goal:', key: true }, { text: ' build the app' }])

  const nested = mdLite('- a\n  - b\n    - c', 40)
  expect(nested.map(l => l.lead)).toEqual(['• ', '  • ', '    • '])

  const code = mdLite('use `orch status --json` now', 40)
  expect(code[0]?.runs).toEqual([{ text: 'use ' }, { text: 'orch status --json', code: true }, { text: ' now' }])
  expect(code.map(lineText).join('')).not.toContain('`')

  const bold = mdLite('**bold** text', 40)
  expect(bold[0]?.runs).toEqual([{ text: 'bold', bold: true }, { text: ' text' }])

  expect(mdLite('- **goal:** do it', 40)[0]?.runs[0]).toEqual({ text: 'goal:', key: true })
  expect(lineText(mdLite('an `unclosed tick and **open', 40)[0]!)).toBe('an `unclosed tick and **open')
})

test('mdLite: wraps with hanging indents, hard-breaks long tokens, folds blank runs', () => {
  const long = mdLite(`- ${'word '.repeat(40).trim()}`, 40)
  expect(long.length).toBeGreaterThan(1)
  expect(widest(long)).toBeLessThanOrEqual(40)
  expect(long.slice(1).every(l => l.lead === '  ')).toBe(true)

  const path = mdLite(`x ${'/a'.repeat(35)} y`, 30)
  expect(widest(path)).toBeLessThanOrEqual(30)
  expect(path.map(l => l.runs.map(r => r.text).join('')).join('')).toContain('/a/a')

  const blanks = mdLite('one\n\n\n\ntwo\n\n', 40)
  expect(blanks.map(lineText)).toEqual(['one', '', 'two'])

  const real = mdLite(REAL_STEP, 56)
  expect(widest(real)).toBeLessThanOrEqual(56)
  expect(real.some(l => l.runs.some(r => r.text.includes('`')))).toBe(false)
  expect(real.map(lineText).join(' ')).toContain('test-unit,…')

  for (const width of [12, 20, 33, 56, 80]) expect(widest(mdLite(REAL_GOAL, width))).toBeLessThanOrEqual(width)
  // A source line that continues a bullet joins it.
  expect(lineText(mdLite(REAL_GOAL, 400)[0]!)).toContain('uBlock Origin and uBO Lite')
})

test('goalLine takes the goal bullet, else the first line', () => {
  expect(goalLine('- goal: build the app')).toBe('build the app')
  expect(goalLine('- **goal:** turn `x` into y\n- approach: z')).toBe('turn x into y')
  expect(goalLine(REAL_GOAL)).toMatch(/^Chrome extensions .* uBlock Origin and uBO Lite work end to end\./)
  expect(goalLine('Fix the **thing**\nmore')).toBe('Fix the thing')
  expect(goalLine(null)).toBeNull()
  expect(goalLine('  \n')).toBeNull()
})

const st = (spec: string) => [...spec].map(c => (c === 'd' ? 'done' : c === 'c' ? 'current' : 'pending') as ItemState)
const foldOf = (spec: string) => fold(st(spec), s => s)

test('fold: done runs and later items fold separately, the current and the next item always show', () => {
  expect(foldOf('dddddcpppppp')).toEqual([
    { kind: 'done', from: 0, to: 4 }, { kind: 'item', index: 5 }, { kind: 'item', index: 6 },
    { kind: 'later', from: 7, to: 11 },
  ])
  // Under three later items nothing folds; one done item does not fold either.
  expect(foldOf('ddcpp').map(r => r.kind)).toEqual(['done', 'item', 'item', 'item'])
  expect(foldOf('dcpppp').map(r => r.kind)).toEqual(['item', 'item', 'item', 'later'])
  expect(foldOf('dcppp')).toEqual([
    { kind: 'item', index: 0 }, { kind: 'item', index: 1 }, { kind: 'item', index: 2 }, { kind: 'later', from: 3, to: 4 },
  ])
  expect(foldOf('dddddd')).toEqual([{ kind: 'done', from: 0, to: 5 }])
  expect(foldOf('dcp')).toEqual([{ kind: 'item', index: 0 }, { kind: 'item', index: 1 }, { kind: 'item', index: 2 }])
  expect(foldOf('')).toEqual([])
  // Not-done items before the current one stay in view; two done runs fold one by one.
  const two = foldOf('ddpddcpppp')
  expect(two.map(r => r.kind)).toEqual(['done', 'item', 'done', 'item', 'item', 'later'])
  // Every index exactly once, in order.
  for (const spec of ['dddddcpppppp', 'ddpdpppp', 'pdpdcdpdpp', 'ccc', 'pppppppp', 'ddpddcpppp']) {
    const covered = foldOf(spec).flatMap(r => (r.kind === 'item' ? [r.index] : Array.from({ length: r.to - r.from + 1 }, (_, i) => r.from + i)))
    expect(covered).toEqual([...spec].map((_, i) => i))
  }
})

test('a divider is exactly its width: title, count and fill; a long title is clipped and keeps both ends', () => {
  expect(dividerLine('Task agents', '2 running', 56)).toBe(`── Task agents · 2 running ${'─'.repeat(29)}`)
  expect(dividerLine('Advanced options', undefined, 56)).toBe(`── Advanced options ${'─'.repeat(36)}`)
  for (const width of [12, 20, 40, 56, 80]) {
    for (const [title, right] of [['Needs you', '1 ready to send, 1 open'], ['x'.repeat(100), undefined], ['Steps (M12)', '4/7']] as const) {
      const row = dividerLine(title, right, width)
      expect(row).toHaveLength(width)
      expect(row.startsWith('── ')).toBe(true)
      expect(row).toMatch(/ ─{2,}$/)
    }
  }
  expect(dividerLine('x'.repeat(100), undefined, 20)).toBe(`── ${'x'.repeat(13)}… ──`)
  // The count outlives a clipped title where it fits.
  expect(dividerLine('Needs you', '1 pending', 20)).toBe('── N… · 1 pending ──')
})

test('a heading is the upper-cased title between heavy rules, exactly its width', () => {
  expect(headingLine('this session', 30)).toBe(`━━ THIS SESSION ${'━'.repeat(14)}`)
  for (const width of [14, 20, 58]) {
    const row = headingLine('also in this repo', width)
    expect(row).toHaveLength(width)
    expect(row.startsWith('━━ ')).toBe(true)
    expect(row.endsWith('━')).toBe(true)
  }
})

test('bar layout aligns labels and tails, with no tilde', () => {
  const bars = [{ label: 'Steps', tail: stepsTail(50, 1, 2) }, { label: 'Overall', tail: overallTail(43, true) }]
  expect(bars.map(b => b.tail)).toEqual(['1/2 · 50%', ' 43%  estimate'])
  expect(barLayout(56, bars)).toEqual({ labelW: 9, barW: 24, tailW: 14 })
  expect(barLayout(30, bars).barW).toBe(10)
  expect(barCells(43, 24)).toBe(10)
  expect(barCells(100, 24)).toBe(24)
  expect(barCells(0, 24)).toBe(0)
  expect(overallTail(100, false)).toBe('100%')
})

const T0 = Date.parse('2026-10-29T10:00Z')
const task = (over: Partial<StatusTask>): StatusTask => ({
  id: 'r/t', repo: 'r', slug: 't', task_dir: null, repo_path: null, worktree: null, in_cwd: true,
  state: 'implementing', state_words: 'Building', mode: null, shape: null, program: false, milestone: null,
  milestone_no: null, summary: null, updated: '2026-10-29T10:00Z', last_log: null, questions_open: 0,
  running: { roles: [], last_spawn: null },
  steps: { total: null, done: null, percent: null, current: null, items: [] },
  milestones: null, overall: { percent: null, estimate: false, basis: '' }, error: null, ...over,
})

test('stale means an active task with nothing running for over 30 minutes', () => {
  expect(isStale(task({}), T0 + 31 * 60000)).toBe(true)
  expect(isStale(task({}), T0 + 29 * 60000)).toBe(false)
  expect(isStale(task({ state: 'awaiting_approval' }), T0 + 300 * 60000)).toBe(false)
  const running = { roles: [{ role: 'implementer', state: 'in_progress', step: null, note: null }], last_spawn: null }
  expect(isStale(task({ running }), T0 + 300 * 60000)).toBe(false)
  expect(idleMinutes(task({ last_log: '2026-10-29T10:20:30Z x: y' }), T0 + 30 * 60000)).toBe(9)
  expect(idleMinutes(task({ updated: null }), T0)).toBeNull()
})

test('each running role finds its own spawn, not just the newest', () => {
  const spawn = (role: string, tier: string) =>
    ({ ts: '2026-10-29T10:18Z', role, agent: 'orch-implementer', tier, steps: ['1'], milestone: 2, returned: false })
  const [a, b] = [spawn('implementer:a', 'opus/medium'), spawn('implementer:b', 'sonnet/high')]
  const both = task({ running: { roles: [], last_spawn: b, spawns: [a, b] } })
  expect(spawnOf(both, 'implementer:a')?.tier).toBe('opus/medium')
  expect(spawnOf(both, 'implementer:b')?.tier).toBe('sonnet/high')
  expect(spawnOf(both, 'implementer:c')).toBeNull()
  const old = task({ running: { roles: [], last_spawn: b } })   // an orch without `spawns`
  expect(spawnOf(old, 'implementer:b')?.tier).toBe('sonnet/high')
  expect(spawnOf(old, 'implementer:a')).toBeNull()
})

test('tasks needing attention sort first, the rest keep their order', () => {
  const a = task({ id: 'a', state: 'awaiting_approval' })
  const b = task({ id: 'b', state: 'awaiting_approval' })
  const q = task({ id: 'q', state: 'awaiting_approval', questions_open: 2 })
  const e = task({ id: 'e', state: 'awaiting_approval', error: 'bad' })
  expect(sortByAttention([a, b, q, e], T0).map(t => t.id)).toEqual(['q', 'e', 'a', 'b'])
  expect(sortByAttention([a, task({ id: 's' })], T0 + 60 * 60000).map(t => t.id)).toEqual(['s', 'a'])
})

test('lastActivity parses the log line', () => {
  expect(lastActivity(task({ last_log: '2026-10-29T15:17Z implementer: started step(s) 6' }))).toEqual({
    who: 'implementer', text: 'started step(s) 6', at: '2026-10-29T15:17Z',
  })
  expect(lastActivity(task({ last_log: '2026-10-27T07:47Z orchestrator: orchestrator: M4 passed' }))?.text).toBe('M4 passed')
  expect(lastActivity(task({ last_log: '2026-09-28T17:23:19Z orchestrator: CI green' }))?.at).toBe('2026-09-28T17:23:19Z')
  expect(lastActivity(task({}))).toEqual({ who: '', text: 'updated', at: '2026-10-29T10:00Z' })
  expect(lastActivity(task({ updated: null }))).toBeNull()
})

test('hhmm is local wall-clock time', () => {
  const d = new Date(T0)
  expect(hhmm(T0)).toBe(`${String(d.getHours()).padStart(2, '0')}:${String(d.getMinutes()).padStart(2, '0')}`)
})

test('textKey is a stable, versioned hash', () => {
  expect(textKey('abc')).toBe(textKey('abc'))
  expect(textKey('abc')).toMatch(/^p1-[0-9a-f]{14}$/)
  expect(textKey('abd')).not.toBe(textKey('abc'))
  expect(textKey('')).toMatch(/^p1-[0-9a-f]{14}$/)
})

test('askContext drops paths and stays within its limit', () => {
  const items = Array.from({ length: 30 }, (_, i) => ({ id: String(i + 1), title: `s${i}`, done: false, current: false, summary: 'x'.repeat(400) }))
  const big = task({ task_dir: '~/secret/dir', repo_path: '/p', steps: { total: 30, done: 0, percent: 0, current: null, items } })
  const full = askContext([big])
  expect(full).not.toContain('task_dir')
  expect(full).toContain('x'.repeat(400))
  const small = askContext([big], 6000)
  expect(small).not.toContain('x'.repeat(400))
  expect(small.length <= 6000 || !small.includes('xxx')).toBe(true)
  expect(JSON.parse(small)[0].steps.items).toHaveLength(30)
})

test('scope label counts the tasks elsewhere', () => {
  expect(scopeLabel(false, 3)).toBe('[this repo · 3 elsewhere]')
  expect(scopeLabel(false, 0)).toBe('[this repo]')
  expect(scopeLabel(true, 3)).toBe('[all tasks]')
})

// -- the redesigned pane ---------------------------------------------------------------------------

const output = (...tasks: unknown[]) => JSON.stringify({ schema: 1, generated: '2026-10-29T10:30Z', cwd: '/proj', tasks })
const PANE60 = (surface: 'terminal' | 'desktop') => ({ ...PANE, surface })

test('the bars line up and carry no tilde', async ($, on) => {
  const clock = mock.clock(on, { now: NOW })
  world(on)
  await start($, clock)
  for (const surface of ['terminal', 'desktop'] as const) {
    const ui = await $.ui.mount(PANE60(surface))
    const steps = (await ui.find({ type: 'Text', text: /^Steps/ }))?.text ?? ''
    const overall = (await ui.find({ type: 'Text', text: /^Overall/ }))?.text ?? ''
    expect(steps.search(/[█░]/)).toBe(overall.search(/[█░]/))
    expect(steps.search(/[█░]/)).toBeGreaterThan(0)
    const tailAt = (row: string) => row.lastIndexOf('░') + 1
    expect(tailAt(steps)).toBe(tailAt(overall))
    expect(steps + overall).not.toContain('~')
    expect((await ui.find({ type: 'Button', key: 'task:app/build' }))?.text).not.toContain('~')
    await ui.unmount()
  }
})

test('the header shows state words, slug or id, the questions badge, and the scope count', async ($, on) => {
  const clock = mock.clock(on, { now: NOW })
  world(on, { exitCode: 0, stdout: output(PROGRAM, { ...OTHER, questions_open: 2, state: 'awaiting_approval', state_words: 'Waiting for your approval' }), stderr: '' })
  await start($, clock)
  for (const surface of ['terminal', 'desktop'] as const) {
    const ui = await $.ui.mount(PANE60(surface))
    expect((await ui.find({ type: 'Button', key: 'scope' }))?.text).toBe('[this repo · 1 elsewhere]')
    // An open task is a card: its name on the left, its state on the right.
    expect((await ui.find({ type: 'Button', key: 'task:app/build' }))?.text).toBe('▾ build')
    expect((await ui.find({ type: 'Text', text: 'Building' }))).toBeDefined()
    await ui.press({ key: 'scope' })
    expect((await ui.find({ type: 'Button', key: 'scope' }))?.text).toBe('[all tasks]')
    expect((await ui.find({ type: 'Button', key: 'task:app/build' }))?.text).toBe('▾ app/build')
    const heads = (await ui.findAll({ type: 'Button' })).filter(b => b.key?.startsWith('task:'))
    expect(heads.map(b => b.key)).toEqual(['task:other/fix', 'task:app/build'])
    // A folded task keeps its one line: name, then state, the questions badge and the overall percent at the right edge.
    expect(heads[0]?.text).toMatch(/^▸ other\/fix {2,}Waiting for your approval {2}\? 2 questions$/)
    expect(heads[0]?.text).toHaveLength(56)
    await ui.press({ key: 'scope' })
    await ui.unmount()
  }
})

test('the Now section shows the last activity and warns when a task stalls', async ($, on) => {
  const clock = mock.clock(on, { now: NOW })
  const stalled = { ...OTHER, in_cwd: true, state: 'implementing', updated: '2026-10-29T09:00Z',
    last_log: '2026-10-29T09:00Z orchestrator: orchestrator: round 2 pass' }
  const busy = { ...PROGRAM, last_log: '2026-10-29T10:18Z implementer: started step(s) 2' }
  world(on, { exitCode: 0, stdout: output(busy, stalled), stderr: '' })
  await start($, clock)
  for (const surface of ['terminal', 'desktop'] as const) {
    const ui = await $.ui.mount(PANE60(surface))
    expect((await ui.find({ type: 'Text', text: /started step/ }))?.text).toBe('implementer started step(s) 2 · 12m ago')
    expect((await ui.find({ type: 'Text', text: /round 2 pass/ }))?.text).toBe('orchestrator round 2 pass · 1h 30m ago')
    expect((await ui.find({ type: 'Text', text: /^idle/ }))?.text).toBe('idle 1h 30m · nothing running')
    // The stalled task needs attention, so it comes first.
    const heads = (await ui.findAll({ type: 'Button' })).filter(b => b.key?.startsWith('task:'))
    expect(heads.map(b => b.key)).toEqual(['task:other/fix', 'task:app/build'])
    await ui.unmount()
  }
})

test('a failed fetch after a good one keeps the data and says since when', async ($, on) => {
  const clock = mock.clock(on, { now: NOW })
  const w = world(on)
  await start($, clock)
  w.result = { exitCode: 1, stdout: '', stderr: 'boom' }
  await clock.advance(8000)
  for (const surface of ['terminal', 'desktop'] as const) {
    const ui = await $.ui.mount(PANE60(surface))
    const d = new Date(NOW)
    const at = `${String(d.getHours()).padStart(2, '0')}:${String(d.getMinutes()).padStart(2, '0')}`
    expect((await ui.find({ type: 'Text', text: /stale since/ }))?.text).toBe(`stale since ${at}`)
    expect((await ui.find({ type: 'Text', text: /orch status failed/ }))?.text).toBe('orch status failed: boom')
    expect(await ui.find({ type: 'Button', key: 'task:app/build' })).toBeDefined()
    await ui.unmount()
  }
})

test('the card has titled dividers and the goal is folded to one line until pressed', async ($, on) => {
  const clock = mock.clock(on, { now: NOW })
  const long = { ...PROGRAM, summary: '- goal: build the app with `cargo`\n- approach:\n  - first a **thing**\n  - then another' }
  world(on, { exitCode: 0, stdout: output(long), stderr: '' })
  await start($, clock)
  for (const surface of ['terminal', 'desktop'] as const) {
    const ui = await $.ui.mount(PANE60(surface))
    for (const h of ['── Task agents · 1 running ', '── Milestones · 1/3 ', '── Steps (M2) · 1/2 ']) {
      expect(await ui.find({ type: 'Text', text: h })).toBeDefined()
    }
    expect(await ui.find({ type: 'Text', text: 'Goal' })).toBeUndefined()
    expect((await ui.find({ type: 'Button', key: 'goal:app/build' }))?.text).toBe('▸ build the app with cargo')
    expect(await ui.find({ type: 'Text', text: /then another/ })).toBeUndefined()
    await ui.press({ key: 'goal:app/build' })
    expect((await ui.find({ type: 'Button', key: 'goal:app/build' }))?.text).toBe('▾ build the app with cargo')
    expect((await ui.find({ type: 'Text', text: /• goal:/ }))?.text).toBe('• goal: build the app with cargo')
    expect((await ui.find({ type: 'Text', text: /first a thing/ }))?.text).toBe('  • first a thing')
    expect((await ui.find({ type: 'Text', text: /then another/ }))?.text).toBe('  • then another')
    await ui.press({ key: 'goal:app/build' })
    await ui.unmount()
  }
})

test('a long step list folds around the current step and opens on press', async ($, on) => {
  const clock = mock.clock(on, { now: NOW })
  const items = Array.from({ length: 12 }, (_, i) => ({ id: String(i + 1), title: `step ${i + 1}`, done: i < 5, current: i === 5, summary: null }))
  const many = { ...PROGRAM, steps: { ...PROGRAM.steps, total: 12, done: 5, percent: 42, current: ['6'], items } }
  world(on, { exitCode: 0, stdout: output(many), stderr: '' })
  await start($, clock)
  for (const surface of ['terminal', 'desktop'] as const) {
    const ui = await $.ui.mount(PANE60(surface))
    const steps = async () => (await ui.findAll({ type: 'Button' }))
      .filter(b => b.key?.startsWith('step:') || b.key?.startsWith('fold:app/build:steps')).map(b => b.text)
    expect(await steps()).toEqual(['✓ 1–5 done', expect.stringMatching(/^[⠋⠙⠹⠸⠼⠴⠦⠧⠇⠏] 6 step 6$/), '· 7 step 7', '· 5 more'])
    // Later items open and fold on their own: `▴ fold` sits below its run.
    await ui.press({ key: 'fold:app/build:steps:later' })
    const open = await steps()
    expect(open).toHaveLength(9)
    expect(open[0]).toBe('✓ 1–5 done')
    expect(open[8]).toBe('▴ fold')
    // Done items open on their own: `▴ fold done` sits above its run.
    await ui.press({ key: 'fold:app/build:steps:done' })
    const both = await steps()
    expect(both).toHaveLength(14)
    expect(both[0]).toBe('▴ fold done')
    expect(both[5]).toMatch(/^✓ 5 step 5$/)
    expect(both[13]).toBe('▴ fold')
    await ui.press({ key: 'fold:app/build:steps:done' })
    await ui.press({ key: 'fold:app/build:steps:later' })
    expect(await steps()).toHaveLength(4)
    await ui.unmount()
  }
})

const stepColours = async (ui: { findAll: (q: { type: string; text: RegExp }) => Promise<{ props: Record<string, unknown> }[]> }) =>
  (await ui.findAll({ type: 'Text', text: /^█+$/ })).map(t => String(t.props.color)).filter(c => c === 'success')

test('the Steps bar stays one plain colour while a role runs', async ($, on) => {
  const clock = mock.clock(on, { now: NOW })
  world(on)
  await start($, clock)
  const ui = await $.ui.mount(PANE60('terminal'))
  expect(await stepColours(ui)).toEqual(['success'])
  await clock.advance(120)
  expect(await stepColours(ui)).toEqual(['success'])
  // The Overall bar stays one theme colour.
  expect((await ui.findAll({ type: 'Text', text: /^█+$/ })).filter(t => t.props.color === 'claude')).toHaveLength(1)
  await ui.unmount()
})

test('an idle task draws a plain Steps bar', async ($, on) => {
  const clock = mock.clock(on, { now: NOW })
  const idle = { ...PROGRAM, running: { roles: [], last_spawn: null } }
  world(on, { exitCode: 0, stdout: output(idle), stderr: '' })
  await start($, clock)
  const ui = await $.ui.mount(PANE60('terminal'))
  expect(await stepColours(ui)).toEqual(['success'])
  await clock.advance(360)
  expect(await stepColours(ui)).toEqual(['success'])
  await ui.unmount()
})

// -- agents draw their own progress bar (D3) ------------------------------------------------------------

const withRoles = (...roles: { role: string; pct?: unknown }[]) => ({
  ...PROGRAM,
  running: {
    ...PROGRAM.running,
    roles: roles.map(r => ({ role: r.role, state: 'in_progress', step: null, note: null, ...('pct' in r ? { pct: r.pct } : {}) })),
  },
})
const PANE_AT = (columns: number, surface: 'terminal' | 'desktop') => ({ ...PANE, surface, props: { ...PANE.props, bodyColumns: columns } })
type Finder = { findAll: (q: { type: string; text: RegExp }) => Promise<{ text?: string; color?: string }[]> }
// The rows that hold bar cells: the Text whose own text is not only cells (the runs inside a row are separate Texts).
const barRows = async (ui: Finder) =>
  (await ui.findAll({ type: 'Text', text: /[█░]/ })).map(t => t.text ?? '').filter(t => !/^[█░]+$/.test(t))
const cellsOf = (row: string) => (row.match(/[█░]/g) ?? []).length

for (const columns of [60, 160]) {
  test(`an agent that reports pct draws a bar of the Steps bar's width: 40 and 0 do, none does not (${columns} columns)`, async ($, on) => {
    const clock = mock.clock(on, { now: NOW })
    world(on, { exitCode: 0, stdout: output(withRoles({ role: 'implementer', pct: 40 }, { role: 'code-reviewer', pct: 0 }, { role: 'planner' })), stderr: '' })
    await start($, clock)
    for (const surface of ['terminal', 'desktop'] as const) {
      const ui = await $.ui.mount(PANE_AT(columns, surface))
      const rows = await barRows(ui)
      const steps = rows.find(r => r.startsWith('Steps')) ?? ''
      const W = cellsOf(steps)
      expect(W).toBeGreaterThanOrEqual(10)
      const agents = rows.filter(r => !/^(Overall|Steps)/.test(r))
      // implementer at 40 and code-reviewer at 0 have a bar; the planner has none. The 0% row is the full track, shimmering grey.
      expect(agents).toEqual([
        `  ${'█'.repeat(barCells(40, W))}${'░'.repeat(W - barCells(40, W))}  ${agentPctTail(40)}`,
        `  ${'█'.repeat(W)}  ${agentPctTail(0)}`,
      ])
      expect(agents[1]).toMatch(/ {4}0%$/)
      expect(await allText(ui)).toContain('planner')
      expect(Math.max(...agents.map(r => r.length))).toBeLessThanOrEqual(columns)
      await ui.unmount()
    }
  })
}

test('an agent bar takes no pct that is not an integer 0-99', async ($, on) => {
  const clock = mock.clock(on, { now: NOW })
  const bad = [undefined, null, -1, 100, 12.5, '40'].map(pct => ({ role: 'implementer', pct }))
  world(on, { exitCode: 0, stdout: output(withRoles(...bad)), stderr: '' })
  await start($, clock)
  const ui = await $.ui.mount(PANE60('terminal'))
  expect((await barRows(ui)).map(r => r.slice(0, 7).trim())).toEqual(['Overall', 'Steps'])
  await ui.unmount()
})

test('the agent bar moves only through the frame tick: its colours change from frame to frame, its text does not', async ($, on) => {
  const clock = mock.clock(on, { now: NOW })
  world(on, { exitCode: 0, stdout: output(withRoles({ role: 'planner', pct: 70 })), stderr: '' })
  await start($, clock)
  const ui = await $.ui.mount(PANE60('terminal'))
  const runs = async () => (await ui.findAll({ type: 'Text', text: /^█+$/ })).map(t => `${t.text}${String(t.props.color)}`).join('|')
  const text = async () => (await barRows(ui)).join('\n')
  const seen = new Set([await runs()])
  const before = await text()
  for (let k = 0; k < 8; k++) {
    await clock.advance(120)
    seen.add(await runs())
  }
  expect(seen.size).toBeGreaterThan(1)
  // the planner's cells carry the purple gradient, not the Steps bar's `success`
  const hexes = (await ui.findAll({ type: 'Text', text: /^█+$/ })).map(t => String(t.props.color)).filter(c => c.startsWith('#'))
  expect(new Set(hexes).size).toBeGreaterThanOrEqual(2)
  expect(await text()).toBe(before)
  await ui.unmount()
})

test('agentPct accepts only integers 0-99', () => {
  const r = (pct: unknown): StatusRole => ({ role: 'implementer', state: 'in_progress', step: null, note: null, pct } as StatusRole)
  expect(agentPct(r(40))).toBe(40)
  expect(agentPct(r(0))).toBe(0)
  expect(agentPct(r(99))).toBe(99)
  for (const bad of [undefined, null, -1, 100, 12.5, NaN, Infinity, '40']) expect(agentPct(r(bad))).toBeNull()
  expect(agentPct({ role: null, state: null, step: null, note: null })).toBeNull()
  expect(agentPctTail(40)).toBe(' 40%')
  expect(agentPctTail(0)).toBe('  0%')
  expect(agentPctTail(99)).toBe(' 99%')
})

test('the agent bar fills barCells(pct, W) cells for every pct 0-99; none at 0', () => {
  for (const W of [10, 17, 24]) {
    expect(barCells(0, W)).toBe(0)
    for (let p = 0; p <= 99; p++) expect(barCells(p, W)).toBe(Math.min(W, Math.max(0, Math.round((p / 100) * W))))
  }
  // the width a nested row (no Overall/Steps) gets: its 2-column indent, the bar, two spaces and the 4-column tail
  expect(nestedBarW(50)).toBe(24)
  expect(nestedBarW(30)).toBe(22)
  expect(nestedBarW(5)).toBe(10)
})

test('shimmer moves one cell per frame and repeats', () => {
  expect(shimmer(0, 5)).toEqual([])
  const a = shimmer(12, 7)
  expect(a).toHaveLength(12)
  expect(a.every(c => /^#[0-9a-f]{6}$/.test(c))).toBe(true)
  expect(shimmer(12, 7)).toEqual(a)
  expect(shimmer(12, 7 + 18)).toEqual(a)
  for (const filled of [3, 5, 12, 24]) {
    for (let f = 0; f < filled + 7; f++) expect(shimmer(filled, f + 1)).not.toEqual(shimmer(filled, f))
  }
})

test('agent palettes follow the role base name, and shimmer defaults to green', () => {
  const green = agentPalette('implementer')
  expect(agentPalette('implementer:ui')).toBe(green)
  expect(agentPalette(null)).toBe(green)
  expect(agentPalette('orchestrator')).toBe(green)
  expect(agentPalette('planner')).not.toBe(green)
  expect(agentPalette('code-reviewer:a')).toBe(agentPalette('code-reviewer'))
  expect(shimmer(12, 7)).toEqual(shimmer(12, 7, green))
  // Frame 12 puts the highlight at cell 9 of 12: cell 0 is the plain dark end.
  expect(shimmer(12, 12, agentPalette('code-reviewer'))[0]).toBe('#0891b2')
  expect(shimmer(12, 12)[0]).toBe('#16a34a')
  expect(shimmer(12, 7, agentPalette('planner'))).not.toEqual(shimmer(12, 7))
  expect(shimmer(12, 12, agentPalette('toString'))[0]).toBe('#16a34a')
})

// -- Haiku: plain summaries and the Ask box ---------------------------------------------------------

const USAGE = { input_tokens: 1, output_tokens: 1, cache_creation_input_tokens: 0, cache_read_input_tokens: 0 }
type Call = { model: string; effort?: string; prompt: string; system?: string }

// The model beneath the plugin: records each call and answers `reply` (a text, or a failure reason).
function haiku(on: On, reply: (prompt: string) => string | { reason: 'api-error' } = () => 'In plain words.') {
  const calls: Call[] = []
  on('model.complete', (_, e) => {
    calls.push({ model: e.model, effort: e.effort, prompt: e.prompt, system: e.system })
    const r = reply(e.prompt)
    return typeof r === 'string'
      ? { value: { isAnswered: true as const, text: r, usage: USAGE } }
      : { value: { isAnswered: false as const, reason: 'api-error' as const, status: 500, error: 'server_error' as const, usage: USAGE } }
  })
  return calls
}

// $.store in memory, in insertion order, as the engine keeps it.
// An `Error` as a stored value makes reading that key fail.
function memStore(on: On, seed: Record<string, unknown> = {}) {
  const map = new Map<string, unknown>(Object.entries(seed))
  on('store.get', (_, e) => {
    const value = map.get(e.key)
    return value instanceof Error ? { deny: value.message } : { value }
  })
  on('store.set', (_, e) => {
    map.set(e.key, e.value)
    return { value: undefined }
  })
  on('store.delete', (_, e) => {
    map.delete(e.key)
    return { value: undefined }
  })
  on('store.keys', () => ({ value: [...map.keys()] }))
  return map
}

const STEP2_INPUT = plainInput('step', 'second step', 'change thing 2\nand more')

test('expanding a step asks Haiku once for a plain summary and caches it', async ($, on) => {
  const clock = mock.clock(on, { now: NOW })
  world(on)
  const calls = haiku(on)
  const store = memStore(on)
  await start($, clock)
  const ui = await $.ui.mount(PANE60('terminal'))
  expect(calls).toHaveLength(0)
  await ui.press({ key: 'step:app/build:2' })
  expect(calls).toHaveLength(1)
  expect(calls[0]).toMatchObject({ model: 'haiku', effort: 'low' })
  expect(calls[0]?.prompt).toContain('change thing 2')
  expect((await ui.find({ type: 'Text', text: /In plain words/ }))?.text).toBe('✦ In plain words.')
  expect(await ui.find({ type: 'Text', text: /change thing 2/ })).toBeUndefined()
  expect(store.get(`plain:${textKey(STEP2_INPUT)}`)).toEqual({ text: 'In plain words.' })
  await ui.press({ key: 'step:app/build:2' })
  await ui.press({ key: 'step:app/build:2' })
  expect(calls).toHaveLength(1)
  // Raw stays reachable.
  await ui.press({ key: 'raw:step:app/build:2' })
  expect((await ui.find({ type: 'Text', text: /change thing 2/ }))?.text).toBe('change thing 2')
  expect((await ui.find({ type: 'Button', key: 'raw:step:app/build:2' }))?.text).toBe('plain')
  await ui.press({ key: 'raw:step:app/build:2' })
  expect((await ui.find({ type: 'Text', text: /In plain words/ }))?.text).toBe('✦ In plain words.')
  await ui.unmount()
})

test('a summary stored by an earlier session is not asked again', async ($, on) => {
  const clock = mock.clock(on, { now: NOW })
  world(on)
  const calls = haiku(on)
  memStore(on, { [`plain:${textKey(STEP2_INPUT)}`]: { text: 'From the cache.' } })
  await start($, clock)
  for (const surface of ['terminal', 'desktop'] as const) {
    const ui = await $.ui.mount(PANE60(surface))
    await ui.press({ key: 'step:app/build:2' })
    expect((await ui.find({ type: 'Text', text: /From the cache/ }))?.text).toBe('✦ From the cache.')
    await ui.press({ key: 'step:app/build:2' })
    await ui.unmount()
  }
  expect(calls).toHaveLength(0)
})

test('a failed summary keeps the raw text and says why', async ($, on) => {
  const clock = mock.clock(on, { now: NOW })
  world(on)
  haiku(on, () => ({ reason: 'api-error' }))
  const store = memStore(on)
  await start($, clock)
  const ui = await $.ui.mount(PANE60('desktop'))
  await ui.press({ key: 'step:app/build:2' })
  expect((await ui.find({ type: 'Text', text: /change thing 2/ }))?.text).toBe('change thing 2')
  expect((await ui.find({ type: 'Text', text: /no plain summary/ }))?.text).toBe('no plain summary: api-error')
  expect(store.size).toBe(0)
  await ui.unmount()
})

test('the goal and milestones get plain summaries too', async ($, on) => {
  const clock = mock.clock(on, { now: NOW })
  world(on)
  const calls = haiku(on, prompt => (prompt.includes('goal') ? 'The app gets built.' : 'Milestone two.'))
  memStore(on)
  await start($, clock)
  const ui = await $.ui.mount(PANE60('terminal'))
  await ui.press({ key: 'goal:app/build' })
  expect((await ui.find({ type: 'Text', text: /The app gets built/ }))?.text).toBe('✦ The app gets built.')
  await ui.press({ key: 'ms:app/build:2' })
  expect((await ui.find({ type: 'Text', text: /Milestone two/ }))?.text).toBe('✦ Milestone two.')
  expect(calls.map(c => c.model)).toEqual(['haiku', 'haiku'])
  await ui.unmount()
})

test('no model call happens at start, on polls or on draws', async ($, on) => {
  const clock = mock.clock(on, { now: NOW })
  world(on)
  const calls = haiku(on)
  memStore(on)
  await start($, clock)
  const ui = await $.ui.mount(PANE60('terminal'))
  await clock.advance(16000)
  await $.turn.complete({ answer: '', durationMs: 1, isAborted: false, turnId: 't1', reason: 'answer' })
  await clock.settle()
  await ui.press({ key: 'scope' })
  expect(calls).toHaveLength(0)
  await ui.unmount()
})

test('the store keeps the newest 200 summaries', async ($, on) => {
  const clock = mock.clock(on, { now: NOW })
  world(on)
  haiku(on)
  const seed = Object.fromEntries(Array.from({ length: 200 }, (_, i) => [`plain:old${i}`, { text: `t${i}` }]))
  const store = memStore(on, { other: 1, ...seed })
  await start($, clock)
  const ui = await $.ui.mount(PANE60('terminal'))
  await ui.press({ key: 'step:app/build:2' })
  const kept = [...store.keys()].filter(k => k.startsWith('plain:'))
  expect(kept).toHaveLength(200)
  expect(kept).not.toContain('plain:old0')
  expect(kept).toContain('plain:old1')
  expect(kept).toContain(`plain:${textKey(STEP2_INPUT)}`)
  expect(store.get('other')).toBe(1)
  await ui.unmount()
})

test('the Ask box answers a question from the status of the shown tasks', async ($, on) => {
  const clock = mock.clock(on, { now: NOW })
  world(on)
  const calls = haiku(on, () => 'The implementer is on step 2.')
  memStore(on)
  await start($, clock)
  for (const surface of ['terminal', 'desktop'] as const) {
    const ui = await $.ui.mount(PANE60(surface))
    expect(await ui.find({ type: 'Input', key: 'ask' })).toBeUndefined()
    await ui.press({ key: 'tab:ask' })
    expect((await ui.find({ type: 'Input', key: 'ask' }))?.props.placeholder).toBe('Ask about these tasks…')
    await ui.input({ key: 'ask', text: '   ' })
    expect(calls).toHaveLength(0)
    await ui.input({ key: 'ask', text: 'what is running?' })
    expect(calls).toHaveLength(1)
    expect(calls[0]).toMatchObject({ model: 'haiku', effort: 'low' })
    expect(calls[0]?.prompt).toContain('<status>')
    expect(calls[0]?.prompt).toContain('"id":"app/build"')
    expect(calls[0]?.prompt).not.toContain('other/fix')
    expect(calls[0]?.prompt).toMatch(/Question: what is running\?$/)
    expect((await ui.find({ type: 'Text', text: /^Q:/ }))?.text).toBe('Q: what is running?')
    expect((await ui.find({ type: 'Text', text: /implementer is on step 2/ }))?.text).toBe('The implementer is on step 2.')
    await ui.press({ key: 'ask-clear' })
    expect(await ui.find({ type: 'Text', text: /implementer is on step 2/ })).toBeUndefined()
    expect(await ui.find({ type: 'Button', key: 'ask-clear' })).toBeUndefined()
    await ui.press({ key: 'tab:ask' })
    calls.length = 0
    await ui.unmount()
  }
})

test('a failed answer says why', async ($, on) => {
  const clock = mock.clock(on, { now: NOW })
  world(on)
  haiku(on, () => ({ reason: 'api-error' }))
  await start($, clock)
  const ui = await $.ui.mount(PANE60('terminal'))
  await ui.press({ key: 'tab:ask' })
  await ui.input({ key: 'ask', text: 'status?' })
  expect((await ui.find({ type: 'Text', text: /no answer/ }))?.text).toBe('no answer: api-error')
  await ui.unmount()
})

test('mobile draws the pane, and its Ask tab says there is no Ask box', async ($, on) => {
  const clock = mock.clock(on, { now: NOW })
  world(on)
  await start($, clock)
  const ui = await $.ui.mount({ ...PANE, surface: 'mobile' })
  expect(await ui.find({ type: 'Button', key: 'task:app/build' })).toBeDefined()
  await ui.press({ key: 'tab:ask' })
  expect(await ui.find({ type: 'Input', key: 'ask' })).toBeUndefined()
  expect((await ui.find({ type: 'Text', text: /not available/ }))?.text).toBe('Ask is not available here.')
  await ui.press({ key: 'tab:more' })
  expect(await ui.find({ type: 'Text', text: 'Advanced options' })).toBeDefined()
  await ui.unmount()
})

// -- lost calls expire --------------------------------------------------------------------------------

const IDLE_OUT = output({ ...PROGRAM, running: { roles: [], last_spawn: null } })

// What a hot reload leaves: an Ask or a summary marked in flight in $.state, and no code left to settle it.
// A seeded key reads as its seed, at the store's own version, until the plugin writes it.
function seedState(on: On, seeds: Record<string, unknown>) {
  const live = new Set(Object.keys(seeds))
  const ticks = { n: 0 }
  on('state.get', async (_, e, next) => {
    const r = await next(e)
    const read = r.value as { value?: unknown; version: number } | undefined
    const seeded = e.plugin === 'orch' && live.has(e.key) && read !== undefined && read.value === undefined
    return seeded ? ({ value: { value: seeds[e.key], version: read.version } } as typeof r) : r
  })
  on('state.set', (_, e, next) => {
    if (e.plugin === 'orch') live.delete(e.key)
    if (e.plugin === 'orch' && e.key === 'frame') ticks.n += 1
    return next(e)
  })
  return ticks
}

// The spinner glyph of a row, which turns only while the 120 ms tick runs.
const glyphOf = async (ui: { find: (q: { type: string; text: RegExp }) => Promise<{ text: string } | undefined> }, re: RegExp) =>
  (await ui.find({ type: 'Text', text: re }))?.text?.[0]

test('an Ask left busy by a lost call expires and the tick stops', { timeoutMs: SLOW_TEST_MS }, async ($, on) => {
  const clock = mock.clock(on, { now: NOW })
  world(on, { exitCode: 0, stdout: IDLE_OUT, stderr: '' })
  const ticks = seedState(on, { ask: { state: 'busy', question: 'status?', at: NOW } })
  await start($, clock)
  const ui = await $.ui.mount(PANE60('terminal'))
  await ui.press({ key: 'tab:ask' })
  const a = await glyphOf(ui, /thinking…/)
  await clock.advance(120)
  expect(await glyphOf(ui, /thinking…/)).not.toBe(a)
  await clock.advance(50000)
  expect(await ui.find({ type: 'Text', text: /thinking/ })).toBeUndefined()
  expect((await ui.find({ type: 'Text', text: /no answer/ }))?.text).toBe('no answer: aborted')
  const settled = ticks.n
  await clock.advance(1200)
  expect(ticks.n).toBe(settled)
  await ui.unmount()
})

test('a summary left pending by a lost call expires, keeps the raw text, and is asked again on re-expand', { timeoutMs: SLOW_TEST_MS }, async ($, on) => {
  const clock = mock.clock(on, { now: NOW })
  world(on, { exitCode: 0, stdout: IDLE_OUT, stderr: '' })
  memStore(on)
  const calls = haiku(on, () => 'Second try.')
  const ticks = seedState(on, {
    expanded: { 'step:app/build:2': true },
    plain: { [textKey(STEP2_INPUT)]: { state: 'pending', at: NOW } },
  })
  await start($, clock)
  const ui = await $.ui.mount(PANE60('terminal'))
  const a = await glyphOf(ui, /plain summary…/)
  await clock.advance(120)
  expect(await glyphOf(ui, /plain summary…/)).not.toBe(a)
  await clock.advance(45000)
  expect(await ui.find({ type: 'Text', text: /plain summary…/ })).toBeUndefined()
  expect((await ui.find({ type: 'Text', text: /no plain summary/ }))?.text).toBe('no plain summary: aborted')
  expect((await ui.find({ type: 'Text', text: /change thing 2/ }))?.text).toBe('change thing 2')
  const settled = ticks.n
  await clock.advance(1200)
  expect(ticks.n).toBe(settled)
  expect(calls).toHaveLength(0)
  await ui.press({ key: 'step:app/build:2' })
  await ui.press({ key: 'step:app/build:2' })
  expect(calls).toHaveLength(1)
  expect((await ui.find({ type: 'Text', text: /Second try/ }))?.text).toBe('✦ Second try.')
  await ui.unmount()
})

// -- code index -----------------------------------------------------------------------------------

test('the Index section sits in the More tab, folded, and opens to the details', async ($, on) => {
  const clock = mock.clock(on, { now: NOW })
  world(on)
  await start($, clock)
  const ui = await $.ui.mount({ ...PANE, surface: 'desktop' })
  expect(await ui.find({ type: 'Text', text: 'Index' })).toBeUndefined()
  await ui.press({ key: 'tab:more' })
  expect(await ui.find({ type: 'Text', text: 'Index' })).toBeDefined()
  // The warning would not fit beside the headline here, so it sits on its own row under it.
  expect((await ui.find({ type: 'Button', key: 'index' }))?.text).toBe('▸ stale · 3 behind · 1.4 GB · revised 3m ago')
  expect((await ui.find({ type: 'Text', text: /stale answers/ }))?.text).toBe('⚠ stale answers')
  expect(await ui.find({ type: 'Text', text: /^contents/ })).toBeUndefined()
  await ui.press({ key: 'index' })
  expect((await ui.find({ type: 'Button', key: 'index' }))?.text).toMatch(/^▾ /)
  expect((await ui.find({ type: 'Text', text: /^commit/ }))?.text).toMatch(/2a465daf7c · 3 commits behind HEAD/)
  expect(await ui.find({ type: 'Text', text: /d5eb5b06fb/ })).toBeDefined()
  expect(await ui.find({ type: 'Text', text: /485,942 files/ })).toBeDefined()
  expect(await ui.find({ type: 'Text', text: /p50 4 ms · p95 31 ms/ })).toBeDefined()
  await ui.press({ key: 'index' })
  expect(await ui.find({ type: 'Text', text: /^contents/ })).toBeUndefined()
  await ui.unmount()
})

test('the Index line is one per pane, not one per task', async ($, on) => {
  const clock = mock.clock(on, { now: NOW })
  world(on)
  await start($, clock)
  const ui = await $.ui.mount({ ...PANE, surface: 'desktop' })
  await ui.press({ key: 'scope' })
  await ui.press({ key: 'task:other/fix' })
  await ui.press({ key: 'tab:more' })
  expect((await ui.findAll({ type: 'Button', key: 'index' }))).toHaveLength(1)
  await ui.unmount()
})

test('a missing orch-index says so, and a bad answer says why', async ($, on) => {
  const clock = mock.clock(on, { now: NOW })
  const w = world(on)
  w.index = { exitCode: 127, stdout: '', stderr: '' }
  await start($, clock)
  let ui = await $.ui.mount({ ...PANE, surface: 'terminal' })
  await ui.press({ key: 'tab:more' })
  expect((await ui.find({ type: 'Text', text: /orch-index/ }))?.text).toBe('orch-index is not installed')
  expect(await ui.find({ type: 'Text', text: /Loading|could not run/ })).toBeUndefined()
  await ui.unmount()

  w.index = { exitCode: 1, stdout: '', stderr: 'error: not a git repository\nmore' }
  await clock.advance(8000)
  // The tab stays open between mounts.
  ui = await $.ui.mount({ ...PANE, surface: 'terminal' })
  expect((await ui.find({ type: 'Text', text: /orch-index/ }))?.text).toBe('orch-index failed: error: not a git repository')
  await ui.unmount()
})

test('indexLook words the state as latest, stale, outdated or not built', () => {
  const look = (o: Partial<IndexStatus>) => indexLook({ ...INDEX, ...o })
  expect(look({ state: 'current' })).toEqual({ color: 'success', words: 'latest' })
  expect(look({ state: 'stale', commits_behind: 1 }).words).toBe('stale · 1 behind')
  expect(look({ state: 'stale', commits_behind: null }).words).toBe('stale')
  expect(look({ state: 'outdated' })).toEqual({ color: 'warning', words: 'outdated' })
  expect(look({ state: 'none' })).toEqual({ color: 'error', words: 'not built' })
  expect(look({ state: 'current', indexing: true }).words).toBe('indexing…')
})

test('index sizes, headline, sparkline and parsing', () => {
  expect(bytesText(512)).toBe('512 B')
  expect(bytesText(675840)).toBe('660 KB')
  expect(bytesText(1503238554)).toBe('1.4 GB')
  expect(indexHeadline(INDEX, NOW)).toBe('1.4 GB · revised 3m ago')
  expect(indexHeadline({ ...INDEX, db_bytes: null, indexed_at: null }, NOW)).toBe('')
  expect(sparkline([1, 8])).toBe('▂█')
  expect(sparkline([0, 0])).toBe('▁▁')
  expect(parseIndex(JSON.stringify(INDEX))?.state).toBe('stale')
  expect(parseIndex('{"schema":2,"state":"current"}')).toBeNull()
  expect(parseIndex('{"schema":1,"state":"weird"}')).toBeNull()
  expect(parseIndex('nope')).toBeNull()
})

test('indexDetails reports only what the index gives, and the fix when not current', () => {
  const none = indexDetails({ ...INDEX, state: 'none' }, NOW).map(r => r.text)
  expect(none).toEqual(['not built', 'run `orch-index index`'])
  const lean: IndexStatus = {
    schema: 1, state: 'current', indexing: false, indexed_commit: 'abc', head_commit: 'abc', commits_behind: 0,
    indexed_at: null, db_bytes: null, counts: null, parse_error_files: 0, parse_error_structural: 0,
  }
  expect(indexDetails(lean, NOW).map(r => r.label)).toEqual(['commit'])
  const rows = indexDetails({ ...INDEX, state: 'outdated', extractor_version: '8', binary_extractor_version: '9' }, NOW)
  expect(rows.find(r => r.label === 'extractor')?.text).toBe('built by v8, this orch-index is v9')
  expect(rows.find(r => r.label === 'answers')?.warn).toBe(true)
  expect(rows.find(r => r.label === 'run time')?.text).toMatch(/^█▂  last 2 runs, slowest 9\.0 s/)
  expect(rows.at(-1)?.label).toBe('fix')
  // A fresh index with one unlabelled query reports label_mix (and possibly by_command) as null.
  const fresh = { ...INDEX, state: 'current' as const, usage: { ...INDEX.usage!, queries: 1, label_mix: null, by_command: null } }
  const freshRows = indexDetails(fresh, NOW)
  expect(freshRows.find(r => r.label === 'answers')).toBeDefined()
  expect(freshRows.find(r => r.label === 'trust')).toBeUndefined()
})

test('placeText names the repo and marks a worktree', () => {
  const t = { repo: 'app', repo_path: '/p/app', worktree: '/p/app/.claude/worktrees/orch-x' } as StatusTask
  expect(placeText(t)).toBe('app · [WT] orch-x')
  expect(placeText({ ...t, worktree: null })).toBe('app')
  expect(placeText({ ...t, repo: null, worktree: null })).toBe('app')
})

test('About lists orch with the installed commit (12 characters) and orch-index', async ($, on) => {
  const clock = mock.clock(on, { now: NOW })
  world(on)
  await start($, clock)
  const ui = await $.ui.mount({ ...PANE, surface: 'desktop' })
  await ui.press({ key: 'tab:more' })
  const all = (await ui.findAll({ type: 'Text', text: /./ })).map(t => t.text).join('\n')
  expect(all).toContain('About')
  expect(all).toContain('v0.1.0')
  expect(all).toContain('abc1234def56')
  expect(all).not.toContain('abc1234def567')
  expect(all).toContain('v0.2.0')
  expect(all).not.toContain('dev')
})

test('About says dev when orch@orch is installed somewhere else than this plugin root', async ($, on) => {
  const clock = mock.clock(on, { now: NOW })
  const w = world(on)
  w.installedAt = '/elsewhere/plugins/cache/orch/orch/0123456789ab'
  await start($, clock)
  const ui = await $.ui.mount({ ...PANE, surface: 'desktop' })
  await ui.press({ key: 'tab:more' })
  const all = (await ui.findAll({ type: 'Text', text: /./ })).map(t => t.text).join('\n')
  expect(all).toContain('v0.1.0')
  expect(all).toContain('dev')
  expect(all).not.toContain('abc1234')
})

// -- the status card, the work panel and the folded tabs (ported from the approved mock) ---------------

const allText = async (ui: { findAll: (q: { type: string; text: RegExp }) => Promise<{ text: string }[]> }) =>
  (await ui.findAll({ type: 'Text', text: /./ })).map(t => t.text).join('\n')

const listOf = (n: number, doneN: number, label: string) => Array.from({ length: n }, (_, k) => {
  const i = k + 1
  return { id: String(i), title: `${label} ${i}`, done: i <= doneN, current: i === doneN + 1, summary: `about ${label} ${i}` }
})

test('the card shows the goal, facts, both bars and the agents; its dividers count milestones and steps', async ($, on) => {
  const clock = mock.clock(on, { now: NOW })
  world(on)
  await start($, clock)
  const ui = await $.ui.mount(PANE60('terminal'))
  const text = await allText(ui)
  for (const want of ['Task agents', '1 running', 'Overall  ', 'Steps    ', 'app · standard · roadmap · M2 (two)', 'implementer', 'Milestones · 1/3', 'Steps (M2) · 1/2']) {
    expect(text).toContain(want)
  }
  expect(text).not.toContain('Now')
  expect(await ui.find({ type: 'Button', key: 'goal:app/build' })).toBeDefined()
  await ui.unmount()
})

test('several agents: three shown, the rest fold behind a count', async ($, on) => {
  const clock = mock.clock(on, { now: NOW })
  const roles = ['implementer:a', 'implementer:b', 'code-reviewer', 'security-reviewer', 'explorer']
  const five = { ...PROGRAM, running: { ...PROGRAM.running, roles: roles.map(role => ({ role, state: 'in_progress', step: null, note: null })) } }
  world(on, { exitCode: 0, stdout: output(five), stderr: '' })
  await start($, clock)
  const ui = await $.ui.mount(PANE60('terminal'))
  expect(await allText(ui)).toContain('5 running')
  expect(await allText(ui)).toContain('code-reviewer')
  expect(await allText(ui)).not.toContain('security-reviewer')
  expect((await ui.find({ type: 'Button', key: 'agents-fold:app/build' }))?.text).toBe('· 2 more')
  await ui.press({ key: 'agents-fold:app/build' })
  expect(await allText(ui)).toContain('explorer')
  expect((await ui.find({ type: 'Button', key: 'agents-fold:app/build' }))?.text).toBe('▴ fold')
  await ui.press({ key: 'agents-fold:app/build' })
  expect(await allText(ui)).not.toContain('explorer')
  await ui.unmount()
})

test('three agents or fewer show no fold row', async ($, on) => {
  const clock = mock.clock(on, { now: NOW })
  world(on)
  await start($, clock)
  const ui = await $.ui.mount(PANE60('terminal'))
  expect(await ui.find({ type: 'Button', key: 'agents-fold:app/build' })).toBeUndefined()
  await ui.unmount()
})

test('a long plan: done and later items fold separately, and an expanded item shows its text', async ($, on) => {
  const clock = mock.clock(on, { now: NOW })
  const ms = Array.from({ length: 12 }, (_, k) => ({
    n: k + 1, goal: `milestone ${k + 1}`, size: 'M', state: k < 6 ? 'done' : k === 6 ? 'current' : 'pending', summary: `about milestone ${k + 1}`,
  }))
  const long = {
    ...PROGRAM, milestone_no: 7,
    milestones: { done: 6, total: 12, items: ms },
    steps: { ...PROGRAM.steps, total: 30, done: 16, percent: 53, current: ['17'], items: listOf(30, 16, 'step') },
  }
  world(on, { exitCode: 0, stdout: output(long), stderr: '' })
  haiku(on, () => 'Plain words.')
  memStore(on)
  await start($, clock)
  const ui = await $.ui.mount(PANE60('terminal'))
  const text = await allText(ui)
  expect(text).toContain('Milestones · 6/12')
  expect(text).toContain('Steps (M7) · 16/30')
  expect(text).toContain('✓ M1–M6 done')
  expect(text).toContain('✓ 1–16 done')
  expect((await ui.find({ type: 'Button', key: 'fold:app/build:steps:later' }))?.text).toBe('· 12 more')

  await ui.press({ key: 'fold:app/build:steps:done' })
  expect((await ui.find({ type: 'Button', key: 'fold:app/build:steps:done' }))?.text).toBe('▴ fold done')
  expect((await ui.find({ type: 'Button', key: 'step:app/build:16' }))?.text).toBe('✓ 16 step 16')
  // Later items stay folded while done items are open.
  expect((await ui.find({ type: 'Button', key: 'fold:app/build:steps:later' }))?.text).toBe('· 12 more')
  await ui.press({ key: 'fold:app/build:steps:later' })
  expect((await ui.find({ type: 'Button', key: 'step:app/build:30' }))?.text).toBe('· 30 step 30')
  await ui.press({ key: 'fold:app/build:steps:done' })
  expect(await allText(ui)).toContain('✓ 1–16 done')

  await ui.press({ key: 'step:app/build:18' })
  expect(await allText(ui)).toContain('✦ Plain words.')
  await ui.unmount()
})

test('one done item and under three later items do not fold', async ($, on) => {
  const clock = mock.clock(on, { now: NOW })
  const small = { ...PROGRAM, steps: { ...PROGRAM.steps, total: 4, done: 1, percent: 25, current: ['2'], items: listOf(4, 1, 'step') } }
  world(on, { exitCode: 0, stdout: output(small), stderr: '' })
  await start($, clock)
  const ui = await $.ui.mount(PANE60('terminal'))
  const keys = (await ui.findAll({ type: 'Button' })).map(b => b.key ?? '')
  expect(keys.filter(k => k.startsWith('fold:app/build:steps'))).toEqual([])
  expect(keys.filter(k => k.startsWith('step:'))).toHaveLength(4)
  await ui.unmount()
})

test('a task without milestones shows no Milestones block, and a task without steps no Steps block', async ($, on) => {
  const clock = mock.clock(on, { now: NOW })
  const single = { ...PROGRAM, program: false, milestone: null, milestone_no: null, milestones: null }
  const w = world(on, { exitCode: 0, stdout: output(single), stderr: '' })
  await start($, clock)
  const ui = await $.ui.mount(PANE60('terminal'))
  const text = await allText(ui)
  expect(text).not.toContain('Milestones')
  expect(text).toContain('Steps')
  expect(text).not.toContain('Steps (M')
  expect(await ui.find({ type: 'Button', key: 'ms:app/build:1' })).toBeUndefined()
  await ui.unmount()

  const bare = { ...single, steps: { ...single.steps, total: null, done: null, percent: null, current: null, items: [] } }
  w.result = { exitCode: 0, stdout: output(bare), stderr: '' }
  await clock.advance(8000)
  const ui2 = await $.ui.mount(PANE60('terminal'))
  expect(await allText(ui2)).not.toContain('Steps (M')
  expect(await ui2.find({ type: 'Button', key: 'step:app/build:1' })).toBeUndefined()
  await ui2.unmount()
})

test('a plan with no real step yet shows "Plan being written." and no step count', async ($, on) => {
  const clock = mock.clock(on, { now: NOW })
  const w = world(on)
  await start($, clock)
  const drafting = { ...PROGRAM, steps: { plan: '~/x/m02-two/plan.md', total: null, done: null, percent: null, current: null, items: [], drafting: true } }
  w.result = { exitCode: 0, stdout: output(drafting), stderr: '' }
  await clock.advance(8000)
  const ui = await $.ui.mount(PANE60('terminal'))
  const text = await allText(ui)
  expect(text).toContain('Plan being written.')
  expect(text).toContain('Steps (M2)')
  expect(text).not.toContain('0/1')
  expect(text).not.toContain('0/0')
  expect(await ui.find({ type: 'Button', key: 'step:other/fix:1' })).toBeUndefined()
  await ui.unmount()
})

test('the tabs start folded, a click opens one and a second click folds it', async ($, on) => {
  const clock = mock.clock(on, { now: NOW })
  world(on)
  await start($, clock)
  const ui = await $.ui.mount(PANE60('terminal'))
  expect((await ui.findAll({ type: 'Button' })).map(b => b.key).filter(k => k?.startsWith('tab:'))).toEqual(['tab:history', 'tab:ask', 'tab:more'])
  expect(await allText(ui)).not.toContain('Advanced options')
  expect(await allText(ui)).not.toContain('No answered questions yet.')
  await ui.press({ key: 'tab:more' })
  expect(await allText(ui)).toContain('Advanced options')
  expect(await allText(ui)).toContain('Milestones')
  await ui.press({ key: 'tab:history' })
  expect(await allText(ui)).not.toContain('Advanced options')
  expect(await allText(ui)).toContain('No answered questions yet.')
  await ui.press({ key: 'tab:history' })
  expect(await allText(ui)).not.toContain('No answered questions yet.')
  await ui.unmount()
})

test('a pane running against an orch with no questions field renders; with one, History lists the answered', async ($, on) => {
  const clock = mock.clock(on, { now: NOW })
  expect('questions' in PROGRAM).toBe(false)
  const w = world(on)
  await start($, clock)
  let ui = await $.ui.mount(PANE60('terminal'))
  await ui.press({ key: 'tab:history' })
  expect(await allText(ui)).toContain('No answered questions yet.')
  await ui.unmount()

  const opt = { label: 'Yes', text: null, kind: null, recommended: true }
  const q = (n: number, status: string, topic: string | null) => ({
    id: `Q${n}`, n, status, text: `Question text ${n}`, topic, group: null, reversible: 'yes', blocks: null, asked_by: null,
    asked: null, options: [opt], answer: `answer ${n}`, answered: '2026-10-29T10:00Z',
  })
  const counts = { open: 0, answered: 1, assumed: 1, withdrawn: 0 }
  const withQs = { ...PROGRAM, questions: { counts, groups: [], open_group: null, open: [], history: [q(2, 'assumed', null), q(1, 'answered', 'Storage')], history_total: 2 } }
  w.result = { exitCode: 0, stdout: output(withQs), stderr: '' }
  await clock.advance(8000)
  ui = await $.ui.mount(PANE60('terminal'))
  const rows = (await ui.findAll({ type: 'Button' })).filter(b => b.key?.startsWith('hist:')).map(b => b.text)
  expect(rows).toEqual(['▸ Question 2: Question text 2', '▸ Question 1: Storage'])
  const text = await allText(ui)
  expect(text).toContain('◆ Auto')
  expect(text).toContain('✓ Answered')
  await ui.press({ key: 'hist:Q1' })
  expect(await allText(ui)).toContain('→ answer 1')
  await ui.unmount()
})

test('AI summaries off shows the source text, calls no model, hides the summary buttons and is remembered', async ($, on) => {
  const clock = mock.clock(on, { now: NOW })
  world(on)
  const calls = haiku(on)
  const store = memStore(on)
  await start($, clock)
  const ui = await $.ui.mount(PANE60('terminal'))
  await ui.press({ key: 'tab:more' })
  expect((await ui.find({ type: 'Button', key: 'opt-ai' }))?.text).toMatch(/^\[x\] AI summaries/)
  await ui.press({ key: 'opt-ai' })
  expect((await ui.find({ type: 'Button', key: 'opt-ai' }))?.text).toMatch(/^\[ \] AI summaries/)
  expect(store.get('opt:ai')).toBe(false)

  await ui.press({ key: 'step:app/build:2' })
  await ui.press({ key: 'goal:app/build' })
  await ui.press({ key: 'ms:app/build:2' })
  expect(calls).toHaveLength(0)
  const text = await allText(ui)
  expect(text).toContain('change thing 2')
  expect(text).not.toContain('✦')
  const keys = (await ui.findAll({ type: 'Button' })).map(b => b.key ?? '')
  expect(keys.filter(k => k.startsWith('plain:') || k.startsWith('raw:'))).toEqual([])

  // On again: the summary button is back.
  await ui.press({ key: 'opt-ai' })
  expect(store.get('opt:ai')).toBe(true)
  expect((await ui.find({ type: 'Button', key: 'plain:step:app/build:2' }))?.text).toBe('✦ plain summary')
  await ui.unmount()
})

test('the AI summaries setting is read from the store at session start', async ($, on) => {
  const clock = mock.clock(on, { now: NOW })
  world(on)
  const calls = haiku(on)
  memStore(on, { 'opt:ai': false })
  await start($, clock)
  const ui = await $.ui.mount(PANE60('terminal'))
  await ui.press({ key: 'step:app/build:2' })
  expect(calls).toHaveLength(0)
  expect(await allText(ui)).toContain('change thing 2')
  await ui.press({ key: 'tab:more' })
  expect((await ui.find({ type: 'Button', key: 'opt-ai' }))?.text).toMatch(/^\[ \] /)
  await ui.unmount()
})

test('askContext sends only the question counts, not the questions', () => {
  const counts = { open: 1, answered: 0, assumed: 0, withdrawn: 0 }
  const t = task({ questions: { counts, groups: [], open_group: null, open: [], history: [], history_total: 0 } })
  const sent = JSON.parse(askContext([t]))[0]
  expect(sent.questions).toEqual({ counts })
  expect(JSON.parse(askContext([task({})]))[0].questions).toBeUndefined()
})

test('askContext never sends the driving session id (driver)', () => {
  const SID = '9f2c1a6e-3b7d-4c58-8a10-5d2e7b4f6a01'
  const sent = askContext([task({ driver: SID })])
  expect(sent).not.toContain(SID)
  expect(JSON.parse(sent)[0]).not.toHaveProperty('driver')
})

// -- answering: Needs you, groups, Next/Send, drafts, auto-answer, notify, History ------------------------

const UNG = '(ungrouped)'
const qopt = (label: string, text: string, recommended = false, kind: string | null = 'explanation') => ({ label, text, kind, recommended })
const mkq = (n: number, over: Partial<StatusQuestion> & Record<string, unknown> = {}): StatusQuestion => ({
  id: `Q${n}`, n, status: 'open', text: `Should item ${n} change?`, topic: `Item ${n}`, group: null, reversible: 'yes', blocks: 'none',
  asked_by: 'orchestrator', asked: '2026-10-29T10:00Z',
  options: [qopt('Keep', 'Nothing changes for you.', true), qopt('Change', 'Uses the new behaviour.')],
  answer: null, answered: null, detail: 'full', ...over,
}) as StatusQuestion
const critical = (n: number) => mkq(n, {
  reversible: 'no', text: `Delete item ${n} for good?`, topic: `Delete ${n}`,
  options: [qopt('Delete', 'The item is gone for good.'), qopt('Keep it', 'Nothing is lost.')],
})
const labelOf = (q: StatusQuestion) => q.group ?? UNG
const counts = (open: number, answered = 0, assumed = 0) => ({ open, answered, assumed, withdrawn: 0 })

// The questions block as `orch status --json` prints it: the first group's open questions in full, the others by count.
function qblock(open: StatusQuestion[], history: StatusQuestion[] = [], answered = 0) {
  const labels = [...new Set(open.map(labelOf))]
  const shown = open.filter(q => (q.visibility ?? 'shown') === 'shown')
  return {
    counts: counts(shown.length, answered),
    groups: labels.map(l => ({ group: l === UNG ? null : l, label: l, counts: counts(shown.filter(q => labelOf(q) === l).length) })),
    open_group: labels[0] ?? null,
    open: labels[0] === undefined ? [] : open.filter(q => labelOf(q) === labels[0]),
    history, history_total: history.length,
  }
}
const withQs = (t: object, open: StatusQuestion[], history: StatusQuestion[] = [], answered = 0) =>
  ({ ...t, questions_open: qblock(open).counts.open, questions: qblock(open, history, answered) })

async function pane($: Engine, on: On, tasks: object[], seed: Record<string, unknown> = {}) {
  const clock = mock.clock(on, { now: NOW })
  const w = world(on, { exitCode: 0, stdout: output(...tasks), stderr: '' })
  const store = memStore(on, seed)
  await start($, clock)
  const ui = await $.ui.mount(PANE60('terminal'))
  return { clock, w, store, ui }
}
type Ui = Awaited<ReturnType<typeof pane>>['ui']
const buttonText = async (ui: Ui, key: string) => (await ui.find({ type: 'Button', key }))?.text
const buttons = async (ui: Ui) => (await ui.findAll({ type: 'Button' })).map(b => b.key ?? '')

test('Needs you: one open question, the recommended option preselected, every option explained', async ($, on) => {
  const reasoned = mkq(2, { options: [qopt('Keep', 'Nothing changes for you.', true), qopt('Change', 'Obvious from the name alone.', false, 'reason')] })
  const { ui } = await pane($, on, [withQs(PROGRAM, [mkq(1), reasoned, critical(3)])])
  const text = await allText(ui)
  expect(text).toContain('── Needs you · 3 open ')
  expect(text).toContain('Should item 1 change?')
  expect(text).toContain('blocks nothing · can be changed later')
  expect(text).toContain('Nothing changes for you.')
  expect(text).toContain('Uses the new behaviour.')
  expect(text).toContain('Recommended')
  // Only the open question shows its options; the others are rows.
  expect(text).not.toContain('Should item 2 change?')
  expect((await buttonText(ui, 'app/build:Q1:o0'))).toMatch(/^● Keep · Recommended$/)
  expect((await buttonText(ui, 'app/build:Q1:o1'))).toMatch(/^○ Change$/)
  await ui.press({ key: 'nav-next:app/build' })
  expect(await allText(ui)).toContain('No explanation: Obvious from the name alone.')
  await ui.unmount()
})

test('Next moves on, a critical question has nothing preselected, the last one sends the batch and wakes once', async ($, on) => {
  const { ui, w, store } = await pane($, on, [withQs(PROGRAM, [mkq(1), mkq(2), critical(3)])])
  w.onAnswers = () => { w.result = { exitCode: 0, stdout: output(PROGRAM), stderr: '' } }
  expect(await buttonText(ui, 'nav-next:app/build')).toBe('Next ›')
  await ui.press({ key: 'nav-next:app/build' })
  expect(await allText(ui)).toContain('Should item 2 change?')
  await ui.press({ key: 'nav-next:app/build' })

  // Question 3 is critical: no option is chosen, so Send takes only the two confirmed ones. It is the last row.
  expect(await allText(ui)).toContain('Delete item 3 for good?')
  expect(await allText(ui)).toContain('blocks nothing · cannot be undone')
  expect(await buttonText(ui, 'send:app/build')).toBe('Send 2 answers')
  expect(await buttonText(ui, 'nav-next:app/build')).toBeUndefined()
  expect(await buttonText(ui, 'app/build:Q3:o0')).toBe('○ Delete')
  expect(await buttonText(ui, 'app/build:Q3:o1')).toBe('○ Keep it')
  expect(w.answers).toEqual([])

  await ui.press({ key: 'app/build:Q3:o1' })
  expect(await buttonText(ui, 'send:app/build')).toBe('Send 3 answers')
  await ui.press({ key: 'send:app/build' })
  expect(w.answers).toEqual([[ORCH, 'answers', '-t', 'app/build', '--via', 'pane', '--', 'Q1', 'Keep', 'Q2', 'Keep', 'Q3', 'Keep it']])
  expect(w.wakes).toEqual([WAKE_TEXT])
  expect(w.wakes[0]).not.toContain('Keep')
  expect(await allText(ui)).not.toContain('Needs you')
  expect(store.get('drafts')).toEqual({})
  await ui.unmount()
})

test('a click counts for Send at once; an unclicked preselection stays out and the rest stay open', async ($, on) => {
  const { ui, w } = await pane($, on, [withQs(PROGRAM, [mkq(1), mkq(2), mkq(3)])])
  await ui.press({ key: 'app/build:Q1:o1' })
  expect(await buttonText(ui, 'app/build:Q1:o1')).toBe('● Change')
  // The clicked question stays in view and is ready, without Next.
  expect(await allText(ui)).toContain('Should item 1 change?')
  expect(await buttonText(ui, 'row:app/build:Q1')).toMatch(/^▸ 1 +Item 1 +ready to send$/)
  expect(await buttonText(ui, 'send:app/build')).toBe('Send 1 answer')
  await ui.press({ key: 'row:app/build:Q3' })
  // Q3 is in view with its preselection, and Q2 is still to ask: only the clicked answer goes.
  expect(await buttonText(ui, 'row:app/build:Q1')).toMatch(/ready to send$/)
  expect(await buttonText(ui, 'row:app/build:Q3')).toMatch(/open$/)
  expect(await buttonText(ui, 'send:app/build')).toBe('Send 1 answer')
  await ui.press({ key: 'send:app/build' })
  expect(w.answers).toEqual([[ORCH, 'answers', '-t', 'app/build', '--via', 'pane', '--', 'Q1', 'Change']])
  expect(w.wakes).toHaveLength(1)
  await ui.unmount()
})

test('a failing orch answers wakes nobody, keeps the picks and shows the error', async ($, on) => {
  const { ui, w, store } = await pane($, on, [withQs(PROGRAM, [mkq(1), mkq(2)])])
  w.answered = { exitCode: 1, stdout: '', stderr: 'orch: boom\nmore' }
  await ui.press({ key: 'app/build:Q1:o1' })
  await ui.press({ key: 'nav-next:app/build' })
  await ui.press({ key: 'send:app/build' })
  expect(w.answers).toHaveLength(1)
  expect(w.wakes).toEqual([])
  expect(await allText(ui)).toContain('orch answers failed: orch: boom')
  expect(JSON.stringify(store.get('drafts'))).toContain('"Q1"')
  expect(JSON.stringify(store.get('drafts'))).toContain('"Q2"')
  // The drafts are still there: a second try with orch working sends both.
  w.answered = { exitCode: 0, stdout: 'ok', stderr: '' }
  await ui.press({ key: 'send:app/build' })
  expect(w.answers[1]).toEqual([ORCH, 'answers', '-t', 'app/build', '--via', 'pane', '--', 'Q1', 'Change', 'Q2', 'Keep'])
  expect(w.wakes).toEqual([WAKE_TEXT])
  expect(await allText(ui)).not.toContain('orch answers failed')
  await ui.unmount()
})

test('a draft for a question that was answered elsewhere is dropped on the refusal, the rest can go', async ($, on) => {
  const { ui, w } = await pane($, on, [withQs(PROGRAM, [mkq(1), mkq(2), mkq(3)])])
  await ui.press({ key: 'nav-next:app/build' })
  await ui.press({ key: 'nav-next:app/build' })
  w.answered = { exitCode: 1, stdout: '', stderr: 'orch: Q2 is answered, not open; nothing written' }
  await ui.press({ key: 'send:app/build' })
  expect(w.wakes).toEqual([])
  expect(await allText(ui)).toContain('The draft for Q2 was dropped; send again.')
  w.answered = { exitCode: 0, stdout: 'ok', stderr: '' }
  await ui.press({ key: 'send:app/build' })
  expect(w.answers[1]).toEqual([ORCH, 'answers', '-t', 'app/build', '--via', 'pane', '--', 'Q1', 'Keep', 'Q3', 'Keep'])
  await ui.unmount()
})

test('an answer travels as one argv element after `--`, never through a shell', async ($, on) => {
  const { ui, w } = await pane($, on, [withQs(PROGRAM, [mkq(1), mkq(2)])])
  const nasty = `x'; rm -rf / $(id) --flag "q" \`y\``
  await ui.input({ key: 'app/build:Q1:own', text: nasty })
  expect(await allText(ui)).toContain(`● Your answer: ${nasty}`)
  await ui.press({ key: 'nav-next:app/build' })
  await ui.press({ key: 'send:app/build' })
  const argv = w.answers[0] ?? []
  expect(argv.slice(0, 7)).toEqual([ORCH, 'answers', '-t', 'app/build', '--via', 'pane', '--'])
  expect(argv.slice(7)).toEqual(['Q1', nasty, 'Q2', 'Keep'])
  expect(w.wakes).toHaveLength(1)
  await ui.unmount()
})

// -- typed text -----------------------------------------------------------------------------------
// What the field shows is what an action acts on. `kind: 'change'` is a keystroke: it reaches `onInput`, never Enter.

const sentArgs = (w: World, n = 0) => (w.answers[n] ?? []).slice(7)

test('typed text goes with Send in place of the preselection, and typing alone changes nothing', async ($, on) => {
  const { ui, w, store } = await pane($, on, [withQs(PROGRAM, [mkq(1)])])
  await ui.input({ key: 'app/build:Q1:own', text: 'my words', kind: 'change' })
  expect(draftsKept(store)).toEqual({})
  expect(w.answers).toEqual([])
  await ui.press({ key: 'send:app/build' })
  expect(sentArgs(w)).toEqual(['Q1', 'my words'])
  await ui.unmount()
})

test('Next and Previous take the typed text of the question they leave', async ($, on) => {
  const { ui, w, store } = await pane($, on, [withQs(PROGRAM, [mkq(1), mkq(2), mkq(3)])])
  await ui.input({ key: 'app/build:Q1:own', text: 'first words', kind: 'change' })
  await ui.press({ key: 'nav-next:app/build' })
  expect(draftsKept(store).Q1?.answer).toBe('first words')
  await ui.input({ key: 'app/build:Q2:own', text: 'second words', kind: 'change' })
  await ui.press({ key: 'nav-prev:app/build' })
  expect(await allText(ui)).toContain('Should item 1 change?')
  await ui.press({ key: 'send:app/build' })
  expect(sentArgs(w)).toEqual(['Q1', 'first words', 'Q2', 'second words'])
  await ui.unmount()
})

test('Skip keeps the typed text and does not send it', async ($, on) => {
  const { ui, w, store } = await pane($, on, [withQs(PROGRAM, [mkq(1), mkq(2)])])
  await ui.input({ key: 'app/build:Q1:own', text: 'kept words', kind: 'change' })
  await ui.press({ key: 'skip:app/build' })
  expect(draftsKept(store).Q1).toMatchObject({ custom: 'kept words', confirmed: false, skipped: true })
  await ui.press({ key: 'app/build:Q2:o1' })
  await ui.press({ key: 'send:app/build' })
  expect(sentArgs(w)).toEqual(['Q2', 'Change'])
  await ui.unmount()
})

test('a click after typing wins over the text, and typing after the click wins again', async ($, on) => {
  const { ui, w, store } = await pane($, on, [withQs(PROGRAM, [mkq(1), mkq(2)])])
  await ui.input({ key: 'app/build:Q1:own', text: 'some words', kind: 'change' })
  await ui.press({ key: 'app/build:Q1:o1' })
  expect(draftsKept(store).Q1).toMatchObject({ custom: null, answer: 'Change' })
  await ui.input({ key: 'app/build:Q1:own', text: 'other words', kind: 'change' })
  await ui.press({ key: 'send:app/build' })
  expect(sentArgs(w)).toEqual(['Q1', 'other words'])
  await ui.unmount()
})

test('a typed answer cleared to nothing is taken back, and a clicked option stays', async ($, on) => {
  const { ui, w } = await pane($, on, [withQs(PROGRAM, [mkq(1), mkq(2)])])
  await ui.press({ key: 'app/build:Q1:o1' })
  await ui.input({ key: 'app/build:Q1:own', text: 'old words' })
  await ui.input({ key: 'app/build:Q1:own', text: '', kind: 'change' })
  await ui.press({ key: 'nav-next:app/build' })
  await ui.input({ key: 'app/build:Q2:own', text: 'old words too' })
  await ui.input({ key: 'app/build:Q2:own', text: '  ', kind: 'change' })
  await ui.press({ key: 'send:app/build' })
  expect(sentArgs(w)).toEqual(['Q1', 'Change', 'Q2', 'Keep'])
  await ui.unmount()
})

test('another row and Accept recommended take the typed text before they act', async ($, on) => {
  const { ui, w, store } = await pane($, on, [withQs(PROGRAM, [mkq(1), mkq(2), mkq(3)])])
  await ui.input({ key: 'app/build:Q1:own', text: 'row words', kind: 'change' })
  await ui.press({ key: 'row:app/build:Q2' })
  expect(draftsKept(store).Q1?.answer).toBe('row words')
  await ui.input({ key: 'app/build:Q2:own', text: 'accept words', kind: 'change' })
  await ui.press({ key: 'accept:app/build' })
  await ui.press({ key: 'send:app/build' })
  expect(sentArgs(w)).toEqual(['Q1', 'row words', 'Q2', 'accept words', 'Q3', 'Keep'])
  await ui.unmount()
})

test('another group takes the typed text, and folding the section keeps it in the field', async ($, on) => {
  const { ui, store } = await pane($, on, [withQs(PROGRAM, [mkq(1, { group: 'look' }), mkq(2, { group: 'api' })])])
  await ui.input({ key: 'app/build:Q1:own', text: 'group words', kind: 'change' })
  await ui.press({ key: 'group:app/build:api' })
  expect(draftsKept(store).Q1?.answer).toBe('group words')
  await ui.press({ key: 'group:app/build:look' })
  await ui.press({ key: 'row:app/build:Q1' })
  await ui.input({ key: 'app/build:Q1:own', text: 'folded words', kind: 'change' })
  await ui.press({ key: 'needs-fold:app/build' })
  await ui.press({ key: 'needs-fold:app/build' })
  expect(await allText(ui)).toContain('● Your answer: folded words')
  await ui.unmount()
})

test('Change answer sends what the change field holds', async ($, on) => {
  const sent = q7Sent('my own way', { detail: 'full', options: Q7_OPTIONS })
  const task = withQs(PROGRAM, [mkq(9)], [sent], 1)
  const { ui, w } = await pane($, on, [task])
  w.ids = extraOut(task, q7Full('my own way'))
  await ui.press({ key: 'nav-prev:app/build' })
  await ui.press({ key: 'chg:app/build:Q7:o1' })
  await ui.input({ key: 'chg:app/build:Q7:own', text: 'another way', kind: 'change' })
  await ui.press({ key: 'chg-send:app/build' })
  expect((w.changes[0] ?? []).slice(-2)).toEqual(['Q7', 'another way'])
  await ui.unmount()
})

test('a second Send while the first wake is still running writes its answers, and the first clears nothing of it', async ($, on) => {
  const { ui, w, clock } = await pane($, on, [withQs(PROGRAM, [mkq(1), mkq(2), mkq(3)])])
  let release = () => {}
  w.submitHang = new Promise<void>(done => { release = done })
  await ui.press({ key: 'app/build:Q1:o1' })
  const first = ui.press({ key: 'send:app/build' })
  await clock.settle()
  expect(w.wakes).toHaveLength(1)
  await ui.press({ key: 'row:app/build:Q2' })
  await ui.press({ key: 'app/build:Q2:o1' })
  w.answered = { exitCode: 1, stdout: '', stderr: 'orch: boom' }
  await ui.press({ key: 'send:app/build' })
  expect(w.answers).toHaveLength(2)
  expect(await allText(ui)).toContain('orch answers failed: orch: boom')
  release()
  await first
  expect(await allText(ui)).toContain('orch answers failed: orch: boom')
  await ui.unmount()
})

// -- what a writer of answers knows while its wake is still running ----------------------------------

const gone = (n: number, over: Partial<StatusQuestion> = {}) =>
  mkq(n, { status: 'answered', answer: 'Change', answered: '2026-10-29T10:31Z', ...over })
// The next `orch answers` leaves `open` (and `sent` in the history) on disk.
const writes = (w: World, open: StatusQuestion[], sent: StatusQuestion[]) => {
  w.onAnswers = () => { w.result = { exitCode: 0, stdout: output(withQs(PROGRAM, open, sent, sent.length)), stderr: '' } }
}
// Every wake from here stays unresolved until the returned call.
const holdWake = (w: World) => {
  let release = () => {}
  w.submitHang = new Promise<void>(done => { release = done })
  return () => release()
}
const lastPairs = (w: World) => {
  const argv = w.answers.at(-1) ?? []
  return argv.slice(argv.indexOf('--') + 1)
}

test('with the wake held, a sent question is not offered, counted or sent again', async ($, on) => {
  const { ui, w, clock } = await pane($, on, [withQs(PROGRAM, [mkq(1), mkq(2)])])
  writes(w, [mkq(2)], [gone(1)])
  const release = holdWake(w)
  await ui.press({ key: 'app/build:Q1:o1' })
  const first = ui.press({ key: 'send:app/build' })
  await clock.settle()
  expect(w.wakes).toHaveLength(1)
  expect(await buttonText(ui, 'needs-fold:app/build')).toMatch(/· 1 (open|ready to send) /)
  expect(await allText(ui)).toContain('Should item 2 change?')   // the next open one comes into view
  writes(w, [], [gone(1), gone(2)])
  await ui.press({ key: 'app/build:Q2:o1' })
  const second = ui.press({ key: 'send:app/build' })
  await clock.settle()
  expect(lastPairs(w)).toEqual(['Q2', 'Change'])
  release()
  await first
  await second
  await ui.unmount()
})

test('a sent question of a loaded second group is not offered again, also when its group cannot be read again', async ($, on) => {
  const open = [mkq(1, { group: 'look' }), mkq(3, { group: 'api' }), mkq(4, { group: 'api' })]
  const api = (ids: StatusQuestion[]) => output({ ...withQs(PROGRAM, open), questions: { ...qblock(open), open_group: 'api', open: ids } })
  const { ui, w, clock } = await pane($, on, [withQs(PROGRAM, open)])
  w.groups.api = api(open.slice(1))
  const release = holdWake(w)
  w.onAnswers = () => {
    w.groups = {}   // the group read after the write fails: what was fetched before is all the pane holds
    w.result = { exitCode: 0, stdout: output(withQs(PROGRAM, [open[0]!, open[2]!], [gone(3, { group: 'api' })], 1)), stderr: '' }
  }
  await ui.press({ key: 'group:app/build:api' })
  await ui.press({ key: 'app/build:Q3:o1' })
  const first = ui.press({ key: 'send:app/build' })
  await clock.settle()
  expect(w.wakes).toHaveLength(1)
  expect(await allText(ui)).toContain('Should item 4 change?')
  expect(await buttonText(ui, 'row:app/build:Q3') ?? '').not.toMatch(/(open|ready to send)$/)
  expect(await ui.find({ type: 'Button', key: 'app/build:Q3:o0' })).toBeUndefined()
  await ui.press({ key: 'app/build:Q4:o1' })
  const second = ui.press({ key: 'send:app/build' })
  await clock.settle()
  expect(lastPairs(w)).toEqual(['Q4', 'Change'])
  release()
  await first
  await second
  await ui.unmount()
})

test('a poll in flight since before the write is waited out, then the status is read again', async ($, on) => {
  const { ui, w, clock } = await pane($, on, [withQs(PROGRAM, [mkq(1), mkq(2)])])
  let answer = () => {}
  w.statusHang = new Promise<void>(done => { answer = done })
  await clock.advance(8000)   // the poll starts and reads the file as it is now
  w.statusHang = undefined
  writes(w, [mkq(2)], [gone(1)])
  const release = holdWake(w)
  await ui.press({ key: 'app/build:Q1:o1' })
  const first = ui.press({ key: 'send:app/build' })
  await clock.settle()
  expect(w.wakes).toHaveLength(0)   // waiting for the poll
  answer()
  await clock.advance(200)
  expect(w.wakes).toHaveLength(1)
  expect(await buttonText(ui, 'needs-fold:app/build')).toMatch(/· 1 (open|ready to send) /)
  expect(await allText(ui)).toContain('Should item 2 change?')
  release()
  await first
  await ui.unmount()
})

test('a failed read after the write frees Send and still wakes once', async ($, on) => {
  const { ui, w, clock } = await pane($, on, [withQs(PROGRAM, [mkq(1), mkq(2)])])
  w.onAnswers = () => { w.result = { exitCode: 1, stdout: '', stderr: 'orch: boom' } }
  const release = holdWake(w)
  await ui.press({ key: 'app/build:Q1:o1' })
  const reads = w.runs.length
  const first = ui.press({ key: 'send:app/build' })
  await clock.settle()
  expect(w.runs.length).toBe(reads + 1)   // the read after the write was tried
  expect(w.wakes).toHaveLength(1)
  expect(await allText(ui)).not.toContain('sending…')
  release()
  await first
  expect(w.wakes).toHaveLength(1)
  await ui.unmount()
})

test('a changed answer shows as changed while its wake is held', async ($, on) => {
  const sent = (answer: string) => q7Sent(answer, { detail: 'full', options: Q7_OPTIONS })
  const task = (answer: string) => withQs(PROGRAM, [mkq(9)], [sent(answer)], 1)
  const { ui, w, clock } = await pane($, on, [task('Add a limit')])
  w.ids = extraOut(task('Add a limit'), q7Full('Add a limit'))
  w.onChange = () => {
    w.ids = extraOut(task('No limit'), q7Full('No limit'))
    w.result = { exitCode: 0, stdout: output(task('No limit')), stderr: '' }
  }
  const release = holdWake(w)
  await ui.press({ key: 'nav-prev:app/build' })
  await ui.press({ key: 'chg:app/build:Q7:o1' })
  const change = ui.press({ key: 'chg-send:app/build' })
  await clock.settle()
  expect(w.wakes).toHaveLength(1)
  expect(await buttonText(ui, 'chg:app/build:Q7:o1')).toMatch(/^● No limit +your answer$/)
  release()
  await change
  await ui.unmount()
})

test('with Auto-answer on, a Send wakes once, also when the write brings up a question it could answer', async ($, on) => {
  const { ui, w, clock } = await pane($, on, [withQs(PROGRAM, [critical(1)])])
  await ui.press({ key: 'tab:more' })
  await ui.press({ key: 'opt-auto' })
  await ui.press({ key: 'tab:more' })   // and back
  writes(w, [mkq(2)], [gone(1, { answer: 'Delete' })])
  const release = holdWake(w)
  await ui.press({ key: 'app/build:Q1:o0' })
  const send = ui.press({ key: 'send:app/build' })
  await clock.settle()
  expect(w.answers).toHaveLength(1)
  expect(w.wakes).toHaveLength(1)
  expect(await allText(ui)).toContain('Should item 2 change?')
  release()
  await send
  await ui.unmount()
})

test('what Auto-answer has answered is not offered while its wake is held', async ($, on) => {
  const { ui, w, clock } = await pane($, on, [withQs(PROGRAM, [mkq(1), critical(2)])])
  writes(w, [critical(2)], [gone(1, { status: 'assumed', answer: 'Keep' })])
  const release = holdWake(w)
  await ui.press({ key: 'tab:more' })
  const auto = ui.press({ key: 'opt-auto' })
  await clock.settle()
  expect(w.wakes).toHaveLength(1)
  await ui.press({ key: 'tab:more' })   // and back
  expect(await buttonText(ui, 'needs-fold:app/build')).toContain('· 1 open ')
  expect(await allText(ui)).toContain('Delete item 2 for good?')
  expect(await ui.find({ type: 'Button', key: 'app/build:Q1:o0' })).toBeUndefined()
  release()
  await auto
  await ui.unmount()
})

// -- what a person does while answers are being written ---------------------------------------------
// The pane stays live from the press on Send until the status has been read back. `holdWrite`: the `orch answers` started
// from here writes and returns only at the returned call.

const holdWrite = (w: World) => {
  let release = () => {}
  w.writeHang = new Promise<void>(done => { release = done })
  return () => { w.writeHang = undefined; release() }
}
const typeIn = (ui: Ui, n: number, text: string) => ui.input({ key: `app/build:Q${n}:own`, text, kind: 'change' })
const unusedToasts = (w: World) => w.toasts.filter(t => t.includes('not used'))
// Presses Send on a clicked Q1 and leaves it held in `orch answers`; the write leaves `open` on disk.
async function sendQ1(p: { ui: Ui; w: World; clock: MockClock }, open: StatusQuestion[], sent = [gone(1)]) {
  await p.ui.press({ key: 'app/build:Q1:o1' })
  writes(p.w, open, sent)
  const release = holdWrite(p.w)
  const done = p.ui.press({ key: 'send:app/build' })
  await p.clock.settle()
  expect(await allText(p.ui)).toContain('sending…')
  return async () => {
    release()
    await done
    await p.clock.settle()
  }
}

// Every way the late text of the sent question leaves its field: none makes it an answer.
const LATE: [string, (ui: Ui) => Promise<unknown>][] = [
  ['left in the field', async () => {}],
  ['submitted with Enter', ui => ui.input({ key: 'app/build:Q1:own', text: 'late words' })],
  ['left by Next', ui => ui.press({ key: 'nav-next:app/build' })],
  ['left by a row', ui => ui.press({ key: 'row:app/build:Q3' })],
  ['left by Skip', ui => ui.press({ key: 'skip:app/build' })],
  ['left by Accept recommended', ui => ui.press({ key: 'accept:app/build' })],
  ['left by folding the section', async ui => {
    await ui.press({ key: 'needs-fold:app/build' })
    await ui.press({ key: 'needs-fold:app/build' })
  }],
  ['left by the scope switch', ui => ui.press({ key: 'scope' })],
]
for (const [how, act] of LATE) {
  test(`text typed for a question while it is being sent, ${how}, is told as unused and joins no later Send`, async ($, on) => {
    const p = await pane($, on, [withQs(PROGRAM, [mkq(1), mkq(2), mkq(3)])])
    const { ui, w, store } = p
    const finish = await sendQ1(p, [mkq(2), mkq(3)])
    await typeIn(ui, 1, 'late words')
    await act(ui)
    await finish()
    expect(sentArgs(w)).toEqual(['Q1', 'Change'])
    expect(draftsKept(store).Q1).toBeUndefined()
    await ui.press({ key: 'row:app/build:Q2' })
    await ui.press({ key: 'app/build:Q2:o1' })
    expect(await buttonText(ui, 'send:app/build')).toBe(how.includes('Accept') ? 'Send 2 answers' : 'Send 1 answer')
    writes(w, [mkq(3)], [gone(1), gone(2)])
    await ui.press({ key: 'send:app/build' })
    expect(lastPairs(w)).toEqual(how.includes('Accept') ? ['Q2', 'Change', 'Q3', 'Keep'] : ['Q2', 'Change'])
    expect(unusedToasts(w)).toHaveLength(1)
    expect(unusedToasts(w)[0]).toContain('Question 1 is no longer open')
    await ui.unmount()
  })
}

test('text typed in another open question during a Send stays in view, and is sent with the next one', async ($, on) => {
  const p = await pane($, on, [withQs(PROGRAM, [mkq(1), mkq(2), mkq(3)])])
  const { ui, w, store } = p
  const finish = await sendQ1(p, [mkq(2), mkq(3)])
  await ui.press({ key: 'row:app/build:Q3' })
  await typeIn(ui, 3, 'half a sen')
  await finish()
  expect(await allText(ui)).toContain('Should item 3 change?')
  expect(draftsKept(store)).toEqual({})   // still only in the field
  await typeIn(ui, 3, 'half a sentence')
  await ui.press({ key: 'row:app/build:Q3' })
  await ui.press({ key: 'send:app/build' })
  expect(lastPairs(w)).toEqual(['Q3', 'half a sentence'])
  expect(unusedToasts(w)).toEqual([])
  await ui.unmount()
})

test('a Send pressed with an unsent question in view leaves that one in view', async ($, on) => {
  const p = await pane($, on, [withQs(PROGRAM, [mkq(1), mkq(2), mkq(3)])])
  const { ui, w, clock } = p
  await ui.press({ key: 'app/build:Q1:o1' })
  await ui.press({ key: 'row:app/build:Q3' })
  writes(w, [mkq(2), mkq(3)], [gone(1)])
  const release = holdWrite(w)
  const send = ui.press({ key: 'send:app/build' })
  await clock.settle()
  await typeIn(ui, 3, 'half a sen')
  release()
  await send
  expect(sentArgs(w)).toEqual(['Q1', 'Change'])
  expect(await allText(ui)).toContain('Should item 3 change?')
  await ui.unmount()
})

// Where a press during a Send takes the view, with four questions of which Q1 is being sent.
const MOVES: [string, (ui: Ui) => Promise<unknown>, string][] = [
  ['a click on an option of a later question', async ui => {
    await ui.press({ key: 'row:app/build:Q3' })
    await ui.press({ key: 'app/build:Q3:o1' })
  }, 'Should item 3 change?'],
  ['Enter in a later question', async ui => {
    await ui.press({ key: 'row:app/build:Q3' })
    await ui.input({ key: 'app/build:Q3:own', text: 'my words' })
  }, 'Should item 3 change?'],
  ['Skip on a later question', async ui => {
    await ui.press({ key: 'row:app/build:Q3' })
    await ui.press({ key: 'skip:app/build' })
  }, 'Should item 4 change?'],
  ['Previous from a later question', async ui => {
    await ui.press({ key: 'row:app/build:Q4' })
    await ui.press({ key: 'nav-prev:app/build' })
  }, 'Should item 3 change?'],
  ['folding with text in a later question', async ui => {
    await ui.press({ key: 'row:app/build:Q3' })
    await typeIn(ui, 3, 'my words')
    await ui.press({ key: 'needs-fold:app/build' })
    await ui.press({ key: 'needs-fold:app/build' })
  }, 'Should item 3 change?'],
  ['a click on another option of the sent question', ui => ui.press({ key: 'app/build:Q1:o0' }), 'Should item 2 change?'],
  ['the way back to the sent question', async ui => {
    await ui.press({ key: 'row:app/build:Q3' })
    await ui.press({ key: 'row:app/build:Q1' })
  }, 'Should item 2 change?'],
]
for (const [how, act, shown] of MOVES) {
  test(`the view after a Send, with ${how} meanwhile`, async ($, on) => {
    const p = await pane($, on, [withQs(PROGRAM, [mkq(1), mkq(2), mkq(3), mkq(4)])])
    const finish = await sendQ1(p, [mkq(2), mkq(3), mkq(4)])
    await act(p.ui)
    await finish()
    expect(await allText(p.ui)).toContain(shown)
    await p.ui.unmount()
  })
}

test('another group and a sent question from History stay in view when a Send ends', async ($, on) => {
  const [a, b] = [mkq(3, { group: 'api' }), mkq(4, { group: 'api' })]
  const old = sentQ(9, 'Keep', { group: 'look' })
  const open = [mkq(1, { group: 'look' }), mkq(2, { group: 'look' }), a, b]
  const p = await pane($, on, [withQs(PROGRAM, open, [old], 1)])
  const { ui, w } = p
  const task = withQs(PROGRAM, open)
  w.groups.api = output({ ...task, questions: { ...qblock(open), open_group: 'api', open: [a, b] } })
  const finish = await sendQ1(p, open.slice(1), [gone(1, { group: 'look' }), old])
  await ui.press({ key: 'group:app/build:api' })
  await ui.press({ key: 'row:app/build:Q4' })
  await typeIn(ui, 4, 'half a sen')
  await finish()
  expect(await allText(ui)).toContain('Should item 4 change?')

  // The same, with the change view of an old answer.
  await ui.press({ key: 'group:app/build:look' })
  await ui.press({ key: 'app/build:Q2:o1' })
  w.onAnswers = () => {
    const left = withQs(PROGRAM, [a, b], [gone(2, { group: 'look' }), gone(1, { group: 'look' }), old], 3)
    // The CLI lists a group whose questions are all answered too.
    const groups = [...left.questions.groups, { group: 'look', label: 'look', counts: counts(0, 3) }]
    w.result = { exitCode: 0, stdout: output({ ...left, questions: { ...left.questions, groups } }), stderr: '' }
  }
  const release = holdWrite(w)
  const send = ui.press({ key: 'send:app/build' })
  await p.clock.settle()
  await ui.press({ key: 'tab:history' })
  await ui.press({ key: 'hist:Q9' })
  await ui.press({ key: 'hist-change:Q9' })
  release()
  await send
  expect(await allText(ui)).toContain('Question 9: Item 9')
  expect(await buttonText(ui, 'chg-keep:app/build')).toBe('Keep it')
  await ui.unmount()
})

test('text typed for a question while Auto-answer takes it is told as unused and joins no later Send', async ($, on) => {
  const { ui, w, clock, store } = await pane($, on, [withQs(PROGRAM, [mkq(1), critical(2)])])
  writes(w, [critical(2)], [gone(1, { status: 'assumed', answer: 'Keep' })])
  const release = holdWrite(w)
  await ui.press({ key: 'tab:more' })
  const auto = ui.press({ key: 'opt-auto' })
  await clock.settle()
  expect(w.answers).toHaveLength(1)
  await ui.press({ key: 'tab:more' })   // and back
  await typeIn(ui, 1, 'late words')
  release()
  await auto
  await clock.settle()
  expect(unusedToasts(w)).toHaveLength(1)
  expect(unusedToasts(w)[0]).toContain('Question 1 is no longer open')
  await ui.press({ key: 'app/build:Q2:o1' })
  await ui.press({ key: 'send:app/build' })
  expect(lastPairs(w)).toEqual(['Q2', 'Keep it'])
  expect(draftsKept(store).Q1).toBeUndefined()
  await ui.unmount()
})

test('Auto-answer leaves what the person answered while it wrote another task\'s answers', async ($, on) => {
  const other = withQs({ ...OTHER, in_cwd: true }, [mkq(1), mkq(2)])
  const { ui, w, clock } = await pane($, on, [withQs(PROGRAM, [mkq(1)]), other])
  const release = holdWrite(w)
  await ui.press({ key: 'tab:more' })
  const auto = ui.press({ key: 'opt-auto' })
  await clock.settle()
  await ui.press({ key: 'tab:more' })   // and back
  await ui.press({ key: 'other/fix:Q1:o1' })
  release()
  await auto
  await clock.settle()
  expect(w.answers.map(a => a.slice(a.indexOf('-t') + 1).filter(x => !/^-|^orch-pane$/.test(x))))
    .toEqual([['app/build', 'Q1', 'Keep'], ['other/fix', 'Q2', 'Keep']])
  await ui.unmount()
})

test('text for a question answered elsewhere is told as unused and joins no Send, in its field or already taken', async ($, on) => {
  const { ui, w, clock, store } = await pane($, on, [withQs(PROGRAM, [mkq(1), mkq(2), mkq(3), mkq(4)])])
  await typeIn(ui, 1, 'taken words')
  await ui.press({ key: 'nav-next:app/build' })
  await typeIn(ui, 2, 'field words')
  w.result = { exitCode: 0, stdout: output(withQs(PROGRAM, [mkq(3), mkq(4)], [gone(1), gone(2)], 2)), stderr: '' }
  await clock.advance(8000)
  expect(unusedToasts(w)).toHaveLength(1)
  expect(unusedToasts(w)[0]).toContain('Questions 1, 2 are no longer open')
  await ui.press({ key: 'app/build:Q3:o1' })
  await ui.press({ key: 'send:app/build' })
  expect(sentArgs(w)).toEqual(['Q3', 'Change'])
  expect(draftsKept(store)).toEqual({})
  await ui.unmount()
})

test('an answer of a group out of view goes once the history has its question', async ($, on) => {
  const open = [mkq(1, { group: 'look' }), mkq(3, { group: 'api' }), mkq(4, { group: 'api' })]
  const { ui, w, clock } = await pane($, on, [withQs(PROGRAM, open)])
  w.groups.api = output({ ...withQs(PROGRAM, open), questions: { ...qblock(open), open_group: 'api', open: open.slice(1) } })
  await ui.press({ key: 'group:app/build:api' })
  await typeIn(ui, 3, 'my words')
  await ui.press({ key: 'group:app/build:look' })
  w.result = { exitCode: 0, stdout: output(withQs(PROGRAM, [open[0]!, open[2]!], [gone(3, { group: 'api' })], 1)), stderr: '' }
  await clock.advance(8000)
  expect(unusedToasts(w)).toHaveLength(1)
  await ui.press({ key: 'app/build:Q1:o1' })
  await ui.press({ key: 'send:app/build' })
  expect(sentArgs(w)).toEqual(['Q1', 'Change'])
  await ui.unmount()
})

test('an answer this session or another one sent as typed is not called unused', async ($, on) => {
  const { ui, w, clock } = await pane($, on, [withQs(PROGRAM, [mkq(1), mkq(2), mkq(3)])])
  await typeIn(ui, 1, 'my words')
  await ui.press({ key: 'nav-next:app/build' })
  const release = holdWrite(w)
  const send = ui.press({ key: 'send:app/build' })
  await clock.settle()
  // On disk, and seen by a poll, before `orch answers` returns.
  w.result = { exitCode: 0, stdout: output(withQs(PROGRAM, [mkq(2), mkq(3)], [gone(1, { answer: 'my wo…' })], 1)), stderr: '' }
  await clock.advance(8000)
  release()
  await send
  await typeIn(ui, 2, 'keep.')
  await ui.press({ key: 'nav-next:app/build' })
  w.result = { exitCode: 0, stdout: output(withQs(PROGRAM, [mkq(3)], [gone(2, { answer: 'Keep' }), gone(1)], 2)), stderr: '' }
  await clock.advance(8000)
  expect(w.answers).toHaveLength(1)
  expect(unusedToasts(w)).toEqual([])
  await ui.unmount()
})

test('a refused Send leaves what was typed while it ran in the fields, and the next one sends it', async ($, on) => {
  const { ui, w, clock } = await pane($, on, [withQs(PROGRAM, [mkq(1), mkq(2), mkq(3)])])
  await ui.press({ key: 'app/build:Q1:o1' })
  w.answered = { exitCode: 1, stdout: '', stderr: 'orch: boom' }
  const release = holdWrite(w)
  const send = ui.press({ key: 'send:app/build' })
  await clock.settle()
  await typeIn(ui, 1, 'late words')
  release()
  await send
  expect(await allText(ui)).toContain('orch answers failed: orch: boom')
  expect(await allText(ui)).toContain('Should item 1 change?')
  expect(unusedToasts(w)).toEqual([])
  w.answered = { exitCode: 0, stdout: 'ok', stderr: '' }
  await ui.press({ key: 'send:app/build' })
  expect(lastPairs(w)).toEqual(['Q1', 'late words'])
  await ui.unmount()
})

test('a Send refused for one question keeps the text of the others, and the text of that one is told as unused', async ($, on) => {
  const { ui, w, clock } = await pane($, on, [withQs(PROGRAM, [mkq(1), mkq(2), mkq(3), mkq(4)])])
  await ui.press({ key: 'app/build:Q1:o1' })
  await ui.press({ key: 'row:app/build:Q2' })
  await ui.press({ key: 'app/build:Q2:o1' })
  w.answered = { exitCode: 1, stdout: '', stderr: 'orch: Q2 is answered, not open; nothing written' }
  const release = holdWrite(w)
  const send = ui.press({ key: 'send:app/build' })
  await clock.settle()
  await typeIn(ui, 2, 'late words')
  release()
  await send
  expect(await allText(ui)).toContain('The draft for Q2 was dropped; send again.')
  expect(unusedToasts(w)).toHaveLength(1)
  expect(unusedToasts(w)[0]).toContain('Question 2 is no longer open')
  w.answered = { exitCode: 0, stdout: 'ok', stderr: '' }
  await ui.press({ key: 'send:app/build' })
  expect(lastPairs(w)).toEqual(['Q1', 'Change'])
  await ui.unmount()
})

test('with no read back, a sent question is not offered again and late text for it is told as unused', async ($, on) => {
  const p = await pane($, on, [withQs(PROGRAM, [mkq(1), mkq(2), mkq(3)])])
  const { ui, w } = p
  const finish = await sendQ1(p, [])
  w.onAnswers = () => { w.result = { exitCode: 1, stdout: '', stderr: 'orch: boom' } }
  await typeIn(ui, 1, 'late words')
  await finish()
  expect(unusedToasts(w)).toHaveLength(1)
  expect(await allText(ui)).toContain('Should item 2 change?')
  expect(await ui.find({ type: 'Button', key: 'row:app/build:Q1' })).toBeUndefined()
  expect(await buttonText(ui, 'needs-fold:app/build')).toContain('· 2 open ')
  await ui.press({ key: 'app/build:Q2:o1' })
  await ui.press({ key: 'send:app/build' })
  expect(lastPairs(w)).toEqual(['Q2', 'Change'])
  await ui.unmount()
})

test('a poll that began before the write and lands long after it does not bring the sent question back', async ($, on) => {
  const { ui, w, clock } = await pane($, on, [withQs(PROGRAM, [mkq(1), mkq(2)])])
  let answer = () => {}
  w.statusHang = new Promise<void>(done => { answer = done })
  await clock.advance(8000)
  w.statusHang = undefined
  writes(w, [mkq(2)], [gone(1)])
  await ui.press({ key: 'app/build:Q1:o1' })
  const send = ui.press({ key: 'send:app/build' })
  await clock.advance(3000)   // longer than the Send waits for a poll
  await send
  answer()
  await clock.settle()
  expect(await ui.find({ type: 'Button', key: 'app/build:Q1:o0' })).toBeUndefined()
  expect(await buttonText(ui, 'needs-fold:app/build')).toMatch(/· 1 (open|ready to send) /)
  await clock.advance(8000)
  expect(await buttonText(ui, 'row:app/build:Q1')).toMatch(/sent$/)
  await ui.unmount()
})

test('a follow-up in view stays there while its parent is sent and read back', async ($, on) => {
  const q8 = follow(8, 7, ['Add a limit'])
  const { ui, w, clock } = await pane($, on, [withQs(PROGRAM, [limit(), q8, mkq(9)])])
  await ui.press({ key: 'app/build:Q7:o0' })
  await ui.press({ key: 'nav-next:app/build' })
  writes(w, [{ ...q8, visibility: 'shown' }, mkq(9)], [gone(7, { answer: 'Add a limit' })])
  let answer = () => {}
  const send = ui.press({ key: 'send:app/build' })
  w.statusHang = new Promise<void>(done => { answer = done })
  await clock.settle()
  expect(sentArgs(w)).toEqual(['Q7', 'Add a limit'])
  expect(await allText(ui)).toContain('sending…')
  expect(await ui.find({ type: 'Button', key: 'row:app/build:Q7' })).toBeUndefined()   // written: gone at once
  expect(await allText(ui)).toContain('Should item 8 change?')
  await typeIn(ui, 8, 'half a sen')
  answer()
  await send
  expect(await allText(ui)).toContain('Should item 8 change?')
  await ui.press({ key: 'nav-next:app/build' })
  await ui.press({ key: 'send:app/build' })
  expect(lastPairs(w)).toEqual(['Q8', 'half a sen', 'Q9', 'Keep'])
  await ui.unmount()
})

test('a change typed while the one before it is written is kept as the next change', async ($, on) => {
  const own = (answer: string) => q7Sent(answer, { detail: 'full', options: Q7_OPTIONS })
  const task = (answer: string) => withQs(PROGRAM, [mkq(9)], [own(answer)], 1)
  const { ui, w, clock } = await pane($, on, [task('my own way')])
  w.ids = extraOut(task('my own way'), q7Full('my own way'))
  w.onChange = () => {
    w.ids = extraOut(task('another way'), q7Full('another way'))
    w.result = { exitCode: 0, stdout: output(task('another way')), stderr: '' }
  }
  await ui.press({ key: 'nav-prev:app/build' })
  await ui.input({ key: 'chg:app/build:Q7:own', text: 'another way' })
  const release = holdWrite(w)
  const change = ui.press({ key: 'chg-send:app/build' })
  await clock.settle()
  await ui.input({ key: 'chg:app/build:Q7:own', text: 'a third way', kind: 'change' })
  await ui.press({ key: 'nav-next:app/build' })
  release()
  await change
  await ui.press({ key: 'nav-prev:app/build' })
  expect(await allText(ui)).toContain('● Your answer: a third way')
  await ui.press({ key: 'chg-send:app/build' })
  expect((w.changes[1] ?? []).slice(-2)).toEqual(['Q7', 'a third way'])
  await ui.unmount()
})

test('afterAnswers, withoutWritten and sameAnswer', () => {
  const list = [limit(), follow(8, 7, ['Add a limit']), follow(9, 7, ['No limit']), mkq(10)]
  const after = (answers: Record<string, string>) => afterAnswers(list, answers).map(q => `${q.id} ${q.visibility ?? 'shown'}`)
  expect(after({})).toEqual(['Q7 shown', 'Q8 hidden', 'Q9 hidden', 'Q10 shown'])
  // A follow-up the answer rules out stays hidden: only orch says that it is not needed.
  expect(after({ Q7: 'Add a limit' })).toEqual(['Q8 shown', 'Q9 hidden', 'Q10 shown'])
  expect(after({ Q7: '' })).toEqual(['Q8 hidden', 'Q9 hidden', 'Q10 shown'])
  // For the rows only, until orch has spoken: what the answers rule out, or cannot be known to show, is kept out.
  const drawn = (answers: Record<string, string>) => afterAnswers(list, answers, [], true).map(q => `${q.id} ${q.visibility ?? 'shown'}`)
  expect(drawn({ Q7: 'Add a limit' })).toEqual(['Q8 shown', 'Q9 not_needed', 'Q10 shown'])
  expect(drawn({ Q7: '' })).toEqual(['Q8 not_needed', 'Q9 not_needed', 'Q10 shown'])
  expect(drawn({})).toEqual(['Q7 shown', 'Q8 hidden', 'Q9 hidden', 'Q10 shown'])
  expect(withoutWritten({ a: { Q1: 'x', Q2: 'y' }, b: { Q1: 'z' } }, { a: { Q1: 'x', Q2: 'older' }, b: { Q1: 'z' } })).toEqual({ a: { Q2: 'y' } })
  expect(sameAnswer('Keep', ' keep. ')).toBe(true)
  expect(sameAnswer('a long ans…', 'a long  answer')).toBe(true)
  expect(sameAnswer('Keep', 'Keep it')).toBe(false)
  expect(sameAnswer(null, 'x')).toBe(false)
})

// -- another session's drafts: one is deleted here only on evidence that its question closed ---------------
// The store is shared, and any draft write here takes the other session's drafts in. A list this pane read before it
// held a draft says nothing about that draft's question by leaving it out.

// What a second session on the same store drafts for a question of app/build.
const theirDraft = (store: Map<string, unknown>, n: number, group: string = UNG) => {
  const stored = (store.get('drafts') ?? {}) as Record<string, Record<string, Draft>>
  const theirs = draft({ custom: 'their words', confirmed: true, answer: 'their words', group })
  store.set('drafts', { ...stored, 'app/build': { ...stored['app/build'], [`Q${n}`]: theirs } })
}
const status = (...tasks: object[]): Ran => ({ exitCode: 0, stdout: output(...tasks), stderr: '' })

test('a draft another session stored for a question asked in a group out of view survives the polls here', async ($, on) => {
  const open = [mkq(1, { group: 'look' }), mkq(2, { group: 'look' }), mkq(3, { group: 'api' })]
  const inApi = (list: StatusQuestion[]) =>
    output({ ...withQs(PROGRAM, list), questions: { ...qblock(list), open_group: 'api', open: list.filter(q => q.group === 'api') } })
  const { ui, w, clock, store } = await pane($, on, [withQs(PROGRAM, open)])
  w.groups.api = inApi(open)
  await ui.press({ key: 'group:app/build:api' })   // its list is loaded here once
  await ui.press({ key: 'group:app/build:look' })
  // Question 9 is asked in `api`, and another session drafts an answer to it.
  const more = [...open, mkq(9, { group: 'api' })]
  w.result = status(withQs(PROGRAM, more))
  w.groups.api = inApi(more)
  theirDraft(store, 9, 'api')
  await ui.press({ key: 'app/build:Q1:o1' })   // a draft write here takes theirs in
  await clock.advance(8000)
  await clock.advance(8000)
  expect(draftsKept(store).Q9?.answer).toBe('their words')
  expect(unusedToasts(w)).toEqual([])
  // Sent there: the history has it, and the draft goes without a word about unused text.
  w.result = status(withQs(PROGRAM, open, [gone(9, { group: 'api', answer: 'their words' })], 1))
  await clock.advance(8000)
  expect(draftsKept(store).Q9).toBeUndefined()
  expect(draftsKept(store).Q1?.answer).toBe('Change')
  expect(unusedToasts(w)).toEqual([])
  await ui.unmount()
})

test('a Send leaves a draft another session stored for a question asked since the last poll', async ($, on) => {
  const { ui, w, clock, store } = await pane($, on, [withQs(PROGRAM, [mkq(1), mkq(2)])])
  await ui.press({ key: 'app/build:Q1:o1' })
  theirDraft(store, 9)
  writes(w, [mkq(2), mkq(9)], [gone(1)])
  await ui.press({ key: 'send:app/build' })
  expect(sentArgs(w)).toEqual(['Q1', 'Change'])
  expect(draftsKept(store).Q9?.answer).toBe('their words')
  expect(unusedToasts(w)).toEqual([])
  await clock.advance(8000)
  expect(draftsKept(store).Q9?.answer).toBe('their words')
  // Withdrawn: a read that began with the draft held here no longer lists its question.
  w.result = status(withQs(PROGRAM, [mkq(2)], [gone(1)], 1))
  await clock.advance(8000)
  expect(draftsKept(store).Q9).toBeUndefined()
  expect(unusedToasts(w)).toHaveLength(1)
  expect(unusedToasts(w)[0]).toContain('Question 9 is no longer open')
  await ui.unmount()
})

test('a Send leaves a draft another session stored for a question in a group this pane has never seen', async ($, on) => {
  const { ui, w, clock, store } = await pane($, on, [withQs(PROGRAM, [mkq(1), mkq(2)])])
  await ui.press({ key: 'app/build:Q1:o1' })
  theirDraft(store, 9, 'api')
  writes(w, [mkq(2), mkq(9, { group: 'api' })], [gone(1)])
  await ui.press({ key: 'send:app/build' })
  expect(sentArgs(w)).toEqual(['Q1', 'Change'])
  expect(draftsKept(store).Q9?.answer).toBe('their words')
  await clock.advance(8000)   // the group is known now, and its list was never loaded here
  await clock.advance(8000)
  expect(draftsKept(store).Q9?.answer).toBe('their words')
  expect(unusedToasts(w)).toEqual([])
  await ui.unmount()
})

test('Accept recommended leaves a draft another session stored for a question asked since the last poll', async ($, on) => {
  const { ui, w, clock, store } = await pane($, on, [withQs(PROGRAM, [mkq(1), mkq(2)])])
  theirDraft(store, 9)
  await ui.press({ key: 'accept:app/build' })
  expect(Object.keys(draftsKept(store)).sort()).toEqual(['Q1', 'Q2', 'Q9'])
  expect(unusedToasts(w)).toEqual([])
  w.result = status(withQs(PROGRAM, [mkq(1), mkq(2), mkq(9)]))
  await clock.advance(8000)
  expect(draftsKept(store).Q9?.answer).toBe('their words')
  expect(unusedToasts(w)).toEqual([])
  await ui.unmount()
})

test('a poll that began before another session\'s draft was taken in here does not delete it', async ($, on) => {
  const { ui, w, clock, store } = await pane($, on, [withQs(PROGRAM, [mkq(1), mkq(2)])])
  let answer = () => {}
  w.statusHang = new Promise<void>(done => { answer = done })
  await clock.advance(8000)   // the poll starts and reads the file as it is now
  w.statusHang = undefined
  w.result = status(withQs(PROGRAM, [mkq(1), mkq(2), mkq(9)]))
  theirDraft(store, 9)
  await ui.press({ key: 'app/build:Q1:o1' })
  answer()
  await clock.settle()
  expect(draftsKept(store).Q9?.answer).toBe('their words')
  expect(unusedToasts(w)).toEqual([])
  await clock.advance(8000)
  expect(draftsKept(store).Q9?.answer).toBe('their words')
  expect(unusedToasts(w)).toEqual([])
  await ui.unmount()
})

test('Auto-answer does not take a question the person sent while it wrote another task\'s answers', async ($, on) => {
  const other = (open: StatusQuestion[], sent: StatusQuestion[] = []) => withQs({ ...OTHER, in_cwd: true }, open, sent, sent.length)
  const { ui, w, clock } = await pane($, on, [withQs(PROGRAM, [mkq(1)]), other([mkq(1), mkq(2)])])
  let release = () => {}
  w.writeHang = new Promise<void>(done => { release = done })
  await ui.press({ key: 'tab:more' })
  const auto = ui.press({ key: 'opt-auto' })
  await clock.settle()   // Auto-answer is writing app/build's answer
  w.writeHang = undefined
  await ui.press({ key: 'tab:more' })   // and back
  await ui.press({ key: 'other/fix:Q1:o1' })
  w.onAnswers = () => { w.result = status(withQs(PROGRAM, [mkq(1)]), other([mkq(2)], [gone(1)])) }
  await ui.press({ key: 'send:other/fix' })   // written and read back
  w.onAnswers = () => {}
  release()
  await auto
  await clock.settle()
  expect(w.answers.map(a => [a[a.indexOf('-t') + 1], ...a.slice(a.indexOf('--') + 1)]))
    .toEqual([['app/build', 'Q1', 'Keep'], ['other/fix', 'Q1', 'Change'], ['other/fix', 'Q2', 'Keep']])
  await ui.unmount()
})

test('with no read back, a question sent from a group the status block does not print is not counted as open', async ($, on) => {
  const open = [mkq(1, { group: 'look' }), mkq(3, { group: 'api' }), mkq(4, { group: 'api' })]
  const { ui, w } = await pane($, on, [withQs(PROGRAM, open)])
  w.groups.api = output({ ...withQs(PROGRAM, open), questions: { ...qblock(open), open_group: 'api', open: open.slice(1) } })
  await ui.press({ key: 'group:app/build:api' })
  await ui.press({ key: 'app/build:Q3:o1' })
  w.onAnswers = () => {
    w.groups = {}
    w.result = { exitCode: 1, stdout: '', stderr: 'orch: boom' }
  }
  await ui.press({ key: 'send:app/build' })
  expect(sentArgs(w)).toEqual(['Q3', 'Change'])
  // Question 4 is the last one to ask in its group, so its preselection counts; question 1 is the other one left.
  expect(await buttonText(ui, 'needs-fold:app/build')).toContain('· 1 ready to send, 1 open ')
  expect(await allText(ui)).toContain('Should item 4 change?')
  await ui.unmount()
})

test('a question the status already counts as sent is not taken off the count again while an older list of its group lasts', async ($, on) => {
  const open = [mkq(1, { group: 'look' }), mkq(3, { group: 'api' }), mkq(4, { group: 'api' })]
  const { ui, w, clock } = await pane($, on, [withQs(PROGRAM, open)])
  w.groups.api = output({ ...withQs(PROGRAM, open), questions: { ...qblock(open), open_group: 'api', open: open.slice(1) } })
  await ui.press({ key: 'group:app/build:api' })
  await ui.press({ key: 'app/build:Q3:o1' })
  const release = holdWrite(w)
  const send = ui.press({ key: 'send:app/build' })
  await clock.settle()
  // On disk, and seen by a poll, before `orch answers` returns; the group cannot be read again, and no read follows.
  w.groups = {}
  w.result = status(withQs(PROGRAM, [open[0]!, open[2]!], [gone(3, { group: 'api' })], 1))
  await clock.advance(8000)
  w.onAnswers = () => { w.result = { exitCode: 1, stdout: '', stderr: 'orch: boom' } }
  release()
  await send
  expect(await ui.find({ type: 'Button', key: 'app/build:Q3:o0' })).toBeUndefined()
  expect(await buttonText(ui, 'needs-fold:app/build')).toContain('· 1 ready to send, 1 open ')
  await ui.unmount()
})

test('a held draft goes when a list of its group read since no longer has its question, or its group has none left', async ($, on) => {
  const open = [mkq(1, { group: 'look' }), mkq(2, { group: 'look' }), mkq(3, { group: 'api' }), mkq(4, { group: 'api' })]
  const inApi = (list: StatusQuestion[]) =>
    output({ ...withQs(PROGRAM, list), questions: { ...qblock(list), open_group: 'api', open: list.filter(q => q.group === 'api') } })
  const { ui, w, clock, store } = await pane($, on, [withQs(PROGRAM, open)])
  w.groups.api = inApi(open)
  await ui.press({ key: 'group:app/build:api' })
  await ui.press({ key: 'app/build:Q3:o1' })
  await ui.press({ key: 'row:app/build:Q4' })
  await ui.press({ key: 'app/build:Q4:o1' })
  // Question 3 is withdrawn (no history entry): the list of `api`, read again while it is in view, has left it out.
  const less = open.filter(q => q.id !== 'Q3')
  w.result = status(withQs(PROGRAM, less))
  w.groups.api = inApi(less)
  await clock.advance(8000)
  expect(Object.keys(draftsKept(store))).toEqual(['Q4'])
  // Question 4 is withdrawn while `look` is in view: the list kept for `api` is old, and its counts say none is left.
  await ui.press({ key: 'group:app/build:look' })
  const look = withQs(PROGRAM, open.slice(0, 2))
  w.result = status({ ...look, questions: { ...look.questions, groups: [...look.questions.groups, { group: 'api', label: 'api', counts: counts(0) }] } })
  await clock.advance(8000)
  expect(draftsKept(store)).toEqual({})
  await ui.unmount()
})

test('a draft goes when orch lists its question as not needed in the group in view', async ($, on) => {
  const q8 = follow(8, 7, ['Add a limit'], { group: 'api' })
  const open = [mkq(1, { group: 'look' }), mkq(4, { group: 'api' }), limit({ group: 'api' }), q8]
  const inApi = (list: StatusQuestion[], sent: StatusQuestion[] = []) =>
    output({ ...withQs(PROGRAM, list, sent, sent.length), questions: { ...qblock(list, sent, sent.length), open_group: 'api', open: list.filter(q => q.group === 'api') } })
  const { ui, w, clock, store } = await pane($, on, [withQs(PROGRAM, open)])
  w.groups.api = inApi(open)
  await ui.press({ key: 'group:app/build:api' })
  await ui.press({ key: 'row:app/build:Q7' })
  await ui.press({ key: 'app/build:Q7:o0' })
  await ui.press({ key: 'row:app/build:Q8' })
  await ui.press({ key: 'app/build:Q8:o1' })
  expect(Object.keys(draftsKept(store)).sort()).toEqual(['Q7', 'Q8'])
  // Question 7 is answered elsewhere with the other option.
  const left = [open[0]!, open[1]!, { ...q8, visibility: 'not_needed' as const }]
  const sent = [gone(7, { group: 'api', answer: 'No limit' })]
  w.result = status(withQs(PROGRAM, left, sent, 1))
  w.groups.api = inApi(left, sent)
  await clock.advance(8000)
  expect(draftsKept(store)).toEqual({})
  expect(await allText(ui)).toContain('Should item 4 change?')
  await ui.unmount()
})

test('a follow-up of two questions that the one just sent rules out is not offered when the other one fits, and its draft waits for orch', async ($, on) => {
  const q9 = mkq(9, { show_if: [{ id: 'Q7', any: ['Add a limit'] }, { id: 'Q8', any: ['Change'] }], visibility: 'hidden' })
  const seed = { drafts: { 'app/build': { Q9: draft({ pick: 'Keep', confirmed: true, answer: 'Keep', group: UNG }) } } }
  const { ui, w, clock, store } = await pane($, on, [withQs(PROGRAM, [limit(), mkq(8), q9])], seed)
  await ui.press({ key: 'app/build:Q7:o1' })
  w.onAnswers = () => { w.result = { exitCode: 1, stdout: '', stderr: 'orch: boom' } }   // no read back
  await ui.press({ key: 'send:app/build' })
  expect(sentArgs(w)).toEqual(['Q7', 'No limit'])
  await ui.press({ key: 'app/build:Q8:o1' })
  expect(await listed(ui)).toEqual(['Q8'])
  expect(await buttonText(ui, 'send:app/build')).toBe('Send 1 answer')
  expect(draftsKept(store).Q9?.answer).toBe('Keep')
  // orch has spoken: not needed.
  w.result = status(withQs(PROGRAM, [mkq(8), { ...q9, visibility: 'not_needed' }], [gone(7, { answer: 'No limit' })], 1))
  await clock.advance(8000)
  expect(await listed(ui)).toContain('Q8')
  expect(draftsKept(store).Q9).toBeUndefined()
  await ui.unmount()
})

test('drafts another session stored for other questions and tasks survive this session\'s writes', async ($, on) => {
  const { ui, store } = await pane($, on, [withQs(PROGRAM, [mkq(1), mkq(2), mkq(3)])])
  await ui.press({ key: 'app/build:Q1:o1' })
  // What a second session on the same store writes.
  const stored = store.get('drafts') as Record<string, Record<string, Draft>>
  const theirs = draft({ pick: 'Change', confirmed: true, answer: 'Change', group: UNG })
  store.set('drafts', { ...stored, 'app/build': { ...stored['app/build'], Q3: theirs }, 'other/fix': { Q1: theirs } })
  await ui.press({ key: 'row:app/build:Q2' })
  await ui.press({ key: 'app/build:Q2:o1' })
  const after = store.get('drafts') as Record<string, Record<string, Draft>>
  expect(Object.keys(after['app/build'] ?? {}).sort()).toEqual(['Q1', 'Q2', 'Q3'])
  expect(after['other/fix']?.Q1?.answer).toBe('Change')
  await ui.unmount()
})

test('Auto-answer leaves a question whose field holds typed text', async ($, on) => {
  const { ui, w } = await pane($, on, [withQs(PROGRAM, [mkq(1), mkq(2)])])
  await ui.input({ key: 'app/build:Q1:own', text: 'mine', kind: 'change' })
  await ui.press({ key: 'tab:more' })
  await ui.press({ key: 'opt-auto' })
  expect(w.answers).toEqual([[ORCH, 'answers', '-t', 'app/build', '--auto', '--as', 'orch-pane', '--', 'Q2', 'Keep']])
  await ui.unmount()
})

test('Accept confirms the recommended answers and leaves a critical question open', async ($, on) => {
  const { ui, w } = await pane($, on, [withQs(PROGRAM, [mkq(1), mkq(2), critical(3), mkq(4, { options: [qopt('A', 'first'), qopt('B', 'second')] })])])
  expect(await buttonText(ui, 'accept:app/build')).toBe('Accept all recommended (2)')
  await ui.press({ key: 'accept:app/build' })
  expect(w.answers).toEqual([])
  expect(await buttonText(ui, 'row:app/build:Q1')).toMatch(/^▸ /)
  expect(await buttonText(ui, 'row:app/build:Q2')).toMatch(/^▸ /)
  expect(await buttonText(ui, 'row:app/build:Q3')).toMatch(/^○ /)
  expect(await allText(ui)).toContain('Delete item 3 for good?')
  expect(await buttonText(ui, 'send:app/build')).toBe('Send 2 answers')
  expect(await allText(ui)).toContain('── Needs you · 2 ready to send, 2 open ')
  await ui.press({ key: 'send:app/build' })
  expect(w.answers[0]).toEqual([ORCH, 'answers', '-t', 'app/build', '--via', 'pane', '--', 'Q1', 'Keep', 'Q2', 'Keep'])
  await ui.unmount()
})

test('Skip for now moves on and a skipped question comes back through its row', async ($, on) => {
  const { ui } = await pane($, on, [withQs(PROGRAM, [mkq(1), mkq(2)])])
  await ui.press({ key: 'skip:app/build' })
  expect(await allText(ui)).toContain('Should item 2 change?')
  expect(await buttonText(ui, 'row:app/build:Q1')).toMatch(/skipped$/)
  // Only one question is left to ask, so there is nothing to skip to.
  expect(await buttonText(ui, 'skip:app/build')).toBeUndefined()
  await ui.press({ key: 'row:app/build:Q1' })
  expect(await allText(ui)).toContain('Should item 1 change?')
  expect(await buttonText(ui, 'row:app/build:Q1')).not.toMatch(/skipped/)
  await ui.unmount()
})

test('a poll keeps the draft and the open question, and a new question joins the end', async ($, on) => {
  const { ui, w, clock } = await pane($, on, [withQs(PROGRAM, [mkq(1), mkq(2)])])
  await ui.press({ key: 'app/build:Q1:o1' })
  // Q9 arrives and sorts first in the data.
  w.result = { exitCode: 0, stdout: output(withQs(PROGRAM, [mkq(9), mkq(1), mkq(2)])), stderr: '' }
  await clock.advance(8000)
  expect(await allText(ui)).toContain('── Needs you · 1 ready to send, 2 open ')
  expect(await allText(ui)).toContain('Should item 1 change?')
  expect(await buttonText(ui, 'app/build:Q1:o1')).toBe('● Change')
  await ui.press({ key: 'nav-next:app/build' })
  expect(await allText(ui)).toContain('Should item 2 change?')
  await ui.press({ key: 'nav-next:app/build' })
  expect(await allText(ui)).toContain('Should item 9 change?')
  await ui.unmount()
})

test('questions of another task are answered against that task', async ($, on) => {
  const other = withQs({ ...OTHER, in_cwd: true }, [mkq(1)])
  const { ui, w } = await pane($, on, [withQs(PROGRAM, [mkq(1)]), other])
  expect(await buttonText(ui, 'send:app/build')).toBe('Send 1 answer')
  expect(await buttonText(ui, 'send:other/fix')).toBe('Send 1 answer')
  await ui.press({ key: 'send:other/fix' })
  expect(w.answers).toEqual([[ORCH, 'answers', '-t', 'other/fix', '--via', 'pane', '--', 'Q1', 'Keep']])
  await ui.press({ key: 'send:app/build' })
  expect(w.answers[1]).toEqual([ORCH, 'answers', '-t', 'app/build', '--via', 'pane', '--', 'Q1', 'Keep'])
  await ui.unmount()
})

test('a Send for another folder\'s task records the answers, says so, and neither wakes nor compacts this session', async ($, on) => {
  const other = withQs({ ...OTHER, in_cwd: false }, [mkq(1)])
  const { ui, w } = await pane($, on, [withQs(PROGRAM, []), other])
  await ui.press({ key: 'tab:more' })
  await ui.press({ key: 'opt-compact-send' })
  await ui.press({ key: 'scope' })
  await ui.press({ key: 'task:other/fix' })
  expect(await allText(ui)).not.toContain('wakes the agent')
  expect(await allText(ui)).toContain("saved for that task's session")
  await ui.press({ key: 'send:other/fix' })
  expect(w.answers).toEqual([[ORCH, 'answers', '-t', 'other/fix', '--via', 'pane', '--', 'Q1', 'Keep']])
  expect(w.wakes).toEqual([])
  expect(w.compacts).toEqual([])
  expect(w.toasts.join(' ')).toContain('next checkpoint')
  expect(w.toasts.join(' ')).not.toContain('woken')
  await ui.unmount()
})

// Two sessions in one folder see the same task; the status each reads differs only in `this_session`. `driver_live` is
// what `orch status` says of the driving session; a key left out is an older orch.
const DRIVEN: [string, Partial<StatusTask>, boolean][] = [
  ['the driving session', { this_session: true, driver_live: true }, true],
  ['another session while the driver is live', { this_session: false, driver_live: true }, false],
  ['a session in the folder once the driver is gone', { this_session: false, driver_live: false }, true],
  ['a task nobody is known to drive', { this_session: false, driver_live: null }, true],
  ['an orch without the key', { this_session: false }, true],
]
for (const [who, flags, woken] of DRIVEN) {
  test(`a Send by ${who}: the answers are written, ${woken ? 'it is woken' : 'nobody is woken or compacted'}`, async ($, on) => {
    const { ui, w } = await pane($, on, [withQs({ ...IDLE_PROGRAM, ...flags }, [mkq(1)])])   // idle: a compaction can run
    await ui.press({ key: 'tab:more' })
    await ui.press({ key: 'opt-compact-send' })
    expect((await allText(ui)).includes("saved for that task's session")).toBe(!woken)
    await ui.press({ key: 'send:app/build' })
    expect(w.answers).toEqual([[ORCH, 'answers', '-t', 'app/build', '--via', 'pane', '--', 'Q1', 'Keep']])
    expect(w.wakes).toEqual(woken ? [WAKE_TEXT] : [])
    expect(w.compacts).toHaveLength(woken ? 1 : 0)
    expect(w.toasts.join(' ').includes('next checkpoint')).toBe(!woken)
    await ui.unmount()
  })

  test(`Auto-answer in ${who}: ${woken ? 'answers and wakes' : 'takes nothing and wakes nobody'}`, async ($, on) => {
    const { ui, w, clock } = await pane($, on, [withQs({ ...PROGRAM, ...flags }, [mkq(1)])])
    await ui.press({ key: 'tab:more' })
    await ui.press({ key: 'opt-auto' })
    await clock.advance(16000)
    expect(w.answers.length > 0).toBe(woken)
    expect(w.wakes.length > 0).toBe(woken)
    await ui.unmount()
  })
}

test('the Needs you section folds to its divider', async ($, on) => {
  const { ui } = await pane($, on, [withQs(PROGRAM, [mkq(1)])])
  expect(await buttonText(ui, 'needs-fold:app/build')).toMatch(/^── Needs you · 1 ready to send ─+$/)
  await ui.press({ key: 'needs-fold:app/build' })
  expect(await allText(ui)).not.toContain('Should item 1 change?')
  expect(await buttonText(ui, 'needs-fold:app/build')).toMatch(/^── ▸ Needs you · 1 ready to send ─+$/)
  await ui.press({ key: 'needs-fold:app/build' })
  expect(await allText(ui)).toContain('Should item 1 change?')
  await ui.unmount()
})

test('a question whose options are not loaded yet says so, and can still be answered in words', async ($, on) => {
  const compact = mkq(1, { detail: 'compact', options: [] })
  const { ui, w } = await pane($, on, [withQs(PROGRAM, [compact])])
  expect(await allText(ui)).toContain('Loading the options…')
  expect(await allText(ui)).toContain('Choose an option first')
  await ui.input({ key: 'app/build:Q1:own', text: 'my words' })
  await ui.press({ key: 'send:app/build' })
  expect(w.answers[0]).toEqual([ORCH, 'answers', '-t', 'app/build', '--via', 'pane', '--', 'Q1', 'my words'])
  await ui.unmount()
})

test('drafts survive a restart: they are read back from the store and sent', async ($, on) => {
  const draft: Draft = { pick: 'Change', custom: null, confirmed: true, skipped: false, group: UNG, answer: 'Change' }
  const { ui, w } = await pane($, on, [withQs(PROGRAM, [mkq(1), mkq(2)])], { drafts: { 'app/build': { Q1: draft } } })
  expect(await buttonText(ui, 'row:app/build:Q1')).toMatch(/^▸ 1 +Item 1 +ready to send$/)
  expect(await allText(ui)).toContain('Should item 2 change?')
  expect(await buttonText(ui, 'send:app/build')).toBe('Send 2 answers')
  await ui.press({ key: 'send:app/build' })
  expect(w.answers[0]).toEqual([ORCH, 'answers', '-t', 'app/build', '--via', 'pane', '--', 'Q1', 'Change', 'Q2', 'Keep'])
  await ui.unmount()
})

test('a draft of a question that is no longer open is dropped by the next poll', async ($, on) => {
  const draft: Draft = { pick: 'Change', custom: null, confirmed: true, skipped: false, group: UNG, answer: 'Change' }
  const { ui, w, clock, store } = await pane($, on, [withQs(PROGRAM, [mkq(1), mkq(2)])], { drafts: { 'app/build': { Q1: draft } } })
  w.result = { exitCode: 0, stdout: output(withQs(PROGRAM, [mkq(2)])), stderr: '' }
  await clock.advance(8000)
  expect(store.get('drafts')).toEqual({})
  expect(await buttonText(ui, 'send:app/build')).toBe('Send 1 answer')
  await ui.unmount()
})

// -- auto-answer ----------------------------------------------------------------------------------------

test('Auto-answer is off until switched on, answers only reversible recommended questions, records Auto and wakes once', async ($, on) => {
  const open = [
    mkq(1), mkq(2), critical(3), mkq(4, { reversible: 'unknown' }), mkq(5, { options: [qopt('A', 'first'), qopt('B', 'second')] }),
    mkq(6, { detail: 'minimal', options: [] }),
  ]
  const { ui, w, clock } = await pane($, on, [withQs(PROGRAM, open)])
  await clock.advance(16000)
  expect(w.answers).toEqual([])
  expect(w.wakes).toEqual([])
  const assumed = [mkq(1, { status: 'assumed', answer: 'Keep', answered: '2026-10-29T10:31Z' }), mkq(2, { status: 'assumed', answer: 'Keep', answered: '2026-10-29T10:31Z' })]
  w.onAnswers = () => { w.result = { exitCode: 0, stdout: output(withQs(PROGRAM, open.slice(2), assumed)), stderr: '' } }

  await ui.press({ key: 'tab:more' })
  expect((await buttonText(ui, 'opt-auto'))).toMatch(/^\[ \] Auto-answer/)
  await ui.press({ key: 'opt-auto' })
  expect((await buttonText(ui, 'opt-auto'))).toMatch(/^\[x\] Auto-answer/)
  expect(w.answers).toEqual([[ORCH, 'answers', '-t', 'app/build', '--auto', '--as', 'orch-pane', '--', 'Q1', 'Keep', 'Q2', 'Keep']])
  expect(w.wakes).toEqual([WAKE_TEXT])
  // Nothing more to take: no second run, no second wake.
  await clock.advance(16000)
  expect(w.answers).toHaveLength(1)
  expect(w.wakes).toHaveLength(1)

  await ui.press({ key: 'tab:history' })
  expect(await allText(ui)).toContain('◆ Auto')
  await ui.unmount()
})

test('Auto-answer leaves a question the person has already touched', async ($, on) => {
  const { ui, w } = await pane($, on, [withQs(PROGRAM, [mkq(1), mkq(2)])])
  await ui.press({ key: 'app/build:Q1:o1' })
  await ui.press({ key: 'tab:more' })
  await ui.press({ key: 'opt-auto' })
  expect(w.answers).toEqual([[ORCH, 'answers', '-t', 'app/build', '--auto', '--as', 'orch-pane', '--', 'Q2', 'Keep']])
  await ui.unmount()
})

test('a refused auto-answer is not retried on every poll and shows the error', async ($, on) => {
  const { ui, w, clock } = await pane($, on, [withQs(PROGRAM, [mkq(1)])])
  w.answered = { exitCode: 1, stdout: '', stderr: 'orch: Q1 is not --reversible yes' }
  await ui.press({ key: 'tab:more' })
  await ui.press({ key: 'opt-auto' })
  await clock.advance(24000)
  expect(w.answers).toHaveLength(1)
  expect(w.wakes).toEqual([])
  expect(await allText(ui)).toContain('orch answers failed')
  await ui.unmount()
})

test('Auto-answer leaves another folder\'s task alone and wakes nobody for it', async ($, on) => {
  const other = withQs({ ...OTHER, in_cwd: false }, [mkq(1)])
  const { ui, w, clock } = await pane($, on, [withQs(PROGRAM, []), other])
  await ui.press({ key: 'tab:more' })
  await ui.press({ key: 'opt-auto' })
  await clock.advance(16000)
  expect(w.answers).toEqual([])
  expect(w.wakes).toEqual([])
  await ui.unmount()
})

// -- notify -------------------------------------------------------------------------------------------

test('Notify tells of a new question, not of the first look, and only while on', async ($, on) => {
  const { ui, w, clock, store } = await pane($, on, [withQs(PROGRAM, [mkq(1)])])
  await ui.press({ key: 'tab:more' })
  await ui.press({ key: 'opt-notify' })
  expect(store.get('opt:notify')).toBe(true)
  await clock.advance(8000)
  expect(w.notes).toEqual([])
  w.result = { exitCode: 0, stdout: output(withQs(PROGRAM, [mkq(1), mkq(2), mkq(3)])), stderr: '' }
  await clock.advance(8000)
  expect(w.notes).toEqual(['build: 2 new questions waiting for you'])
  await ui.press({ key: 'opt-notify' })
  w.result = { exitCode: 0, stdout: output(withQs(PROGRAM, [mkq(1), mkq(2), mkq(3), mkq(4)])), stderr: '' }
  await clock.advance(8000)
  expect(w.notes).toHaveLength(1)
  await ui.unmount()
})

// -- groups and 200 questions ---------------------------------------------------------------------------

function many() {
  const GROUPS: [string, number][] = [['Pane layout', 20], ['Storage', 40], ['Cleanup jobs', 31], ['Release notes', 109]]
  let n = 12
  const open = GROUPS.flatMap(([group, size]) => Array.from({ length: size }, (): StatusQuestion => {
    n += 1
    return n === 33 ? { ...critical(n), group } : mkq(n, { group })
  }))
  return open
}

test('200 questions: groups, a long list drawn as a few rows, a critical one survives Accept, batches send', async ($, on) => {
  const open = many()
  expect(open.length).toBe(200)
  const { ui, w } = await pane($, on, [withQs(PROGRAM, open, [], 12)])
  expect(await allText(ui)).toContain('── Needs you · 200 open ')
  expect(await allText(ui)).toContain('12 of 212 sent')
  expect(await allText(ui)).toContain('Pane layout')
  expect(await allText(ui)).toContain('Release notes')
  expect(await allText(ui)).toContain('· 14 more')
  expect((await buttons(ui)).length).toBeLessThan(30)
  expect(await allText(ui)).toContain('20 left')

  // Storage is another group: its questions come from `orch status --json --question-group Storage`.
  const storage = open.filter(q => q.group === 'Storage')
  w.groups.Storage = output({ ...withQs(PROGRAM, open, [], 12), questions: { ...qblock(open, [], 12), open_group: 'Storage', open: storage } })
  await ui.press({ key: 'group:app/build:Storage' })
  expect(w.groupRuns).toHaveLength(1)
  expect(w.groupRuns[0]).toEqual([ORCH, 'status', '--json', '--cwd', '/proj', '--question-group', 'Storage'])
  expect(await allText(ui)).toContain('Delete item 33 for good?')
  expect((await buttons(ui)).length).toBeLessThan(30)
  expect(await buttonText(ui, 'accept:app/build')).toBe('Accept recommended in Storage (39)')
  await ui.press({ key: 'accept:app/build' })
  // The critical one is still the open question.
  expect(await allText(ui)).toContain('Delete item 33 for good?')
  expect(await buttonText(ui, 'send:app/build')).toBe('Send 39 answers')
  expect(await allText(ui)).toContain('39 ready to send, 161 open')
  await ui.press({ key: 'send:app/build' })
  const argv = w.answers[0] ?? []
  expect(argv.slice(0, 7)).toEqual([ORCH, 'answers', '-t', 'app/build', '--via', 'pane', '--'])
  expect(argv.length).toBe(7 + 39 * 2)
  expect(argv).not.toContain('Q33')
  expect(w.wakes).toHaveLength(1)
  await ui.unmount()
})

test('a pick made in one group survives switching to the ungrouped group', async ($, on) => {
  const open = [mkq(1, { group: 'Area A' }), mkq(2, { group: 'Area A' }), mkq(3)]
  const { ui, w, store } = await pane($, on, [withQs(PROGRAM, open)])
  w.groups[UNG] = output({ ...withQs(PROGRAM, open), questions: { ...qblock(open), open_group: UNG, open: [open[2]] } })
  await ui.press({ key: 'app/build:Q1:o1' })
  expect(JSON.stringify(store.get('drafts'))).toContain('"pick":"Change"')
  expect(JSON.stringify(store.get('drafts'))).toContain('"group":"Area A"')
  await ui.press({ key: `group:app/build:${UNG}` })
  expect(await allText(ui)).toContain('Should item 3 change?')
  expect(JSON.stringify(store.get('drafts'))).toContain('"Q1"')
  expect(JSON.stringify(store.get('drafts'))).toContain('"pick":"Change"')
  // Back in Area A the pick is still the one that shows, and it is ready.
  await ui.press({ key: 'group:app/build:Area A' })
  expect(await buttonText(ui, 'row:app/build:Q1')).toMatch(/ready to send$/)
  await ui.press({ key: 'row:app/build:Q1' })
  expect(await buttonText(ui, 'app/build:Q1:o1')).toBe('● Change')
  await ui.unmount()
})

test('a draft stored before groups were recorded (group null) is kept when a group opens', async ($, on) => {
  const open = [mkq(1, { group: 'Area A' }), mkq(3)]
  const old: Draft = { pick: 'Change', custom: null, confirmed: false, skipped: false, group: null, answer: null }
  const { ui, w, store } = await pane($, on, [withQs(PROGRAM, open)], { drafts: { 'app/build': { Q1: old } } })
  w.groups[UNG] = output({ ...withQs(PROGRAM, open), questions: { ...qblock(open), open_group: UNG, open: [open[1]] } })
  await ui.press({ key: `group:app/build:${UNG}` })
  expect(JSON.stringify(store.get('drafts'))).toContain('"Q1"')
  await ui.unmount()
})

test('a new question in another group does not move the open question on a poll', async ($, on) => {
  const a = [mkq(1, { group: 'Area A' }), mkq(2, { group: 'Area A' })]
  const { ui, w, clock } = await pane($, on, [withQs(PROGRAM, a)])
  await ui.press({ key: 'nav-next:app/build' })
  expect(await allText(ui)).toContain('Should item 2 change?')
  // Q9 blocks everything, so it sorts first and its group becomes the data's open group.
  const open = [mkq(9, { group: 'Area B', blocks: 'all' }), ...a]
  w.result = { exitCode: 0, stdout: output({ ...withQs(PROGRAM, open) }), stderr: '' }
  w.groups['Area A'] = output({ ...withQs(PROGRAM, open), questions: { ...qblock(open), open_group: 'Area A', open: a } })
  await clock.advance(8000)
  expect(await allText(ui)).toContain('Should item 2 change?')
  expect(await allText(ui)).not.toContain('Should item 9 change?')
  // When Area A runs out, the data's first group takes over.
  w.result = { exitCode: 0, stdout: output(withQs(PROGRAM, [open[0]!])), stderr: '' }
  await clock.advance(8000)
  expect(await allText(ui)).toContain('Should item 9 change?')
  await ui.unmount()
})

test('a group that emptied and refills on a poll does not take the open question back', async ($, on) => {
  const a = [mkq(1, { group: 'Area A' })]
  const b = [mkq(3, { group: 'Area B' }), mkq(4, { group: 'Area B' })]
  const { ui, w, clock } = await pane($, on, [withQs(PROGRAM, [...a, ...b])])
  expect(await allText(ui)).toContain('Should item 1 change?')
  // Area A is answered elsewhere: the data's first group, Area B, takes over, and the person moves to Q4.
  w.result = { exitCode: 0, stdout: output(withQs(PROGRAM, b)), stderr: '' }
  await clock.advance(8000)
  await ui.press({ key: 'row:app/build:Q4' })
  expect(await allText(ui)).toContain('Should item 4 change?')
  // An agent parks a follow-up in Area A, and it sorts first.
  const open = [mkq(9, { group: 'Area A', blocks: 'all' }), ...b]
  w.result = { exitCode: 0, stdout: output(withQs(PROGRAM, open)), stderr: '' }
  w.groups['Area B'] = output({ ...withQs(PROGRAM, open), questions: { ...qblock(open), open_group: 'Area B', open: b } })
  await clock.advance(8000)
  expect(await allText(ui)).toContain('Should item 4 change?')
  expect(await allText(ui)).not.toContain('Should item 9 change?')
  await ui.unmount()
})

test('a group that cannot be loaded on a poll keeps the open question for when it can', async ($, on) => {
  const a = [mkq(1, { group: 'Area A' }), mkq(2, { group: 'Area A' })]
  const { ui, w, clock } = await pane($, on, [withQs(PROGRAM, a)])
  await ui.press({ key: 'row:app/build:Q2' })
  expect(await allText(ui)).toContain('Should item 2 change?')
  const open = [mkq(9, { group: 'Area B', blocks: 'all' }), ...a]
  w.result = { exitCode: 0, stdout: output(withQs(PROGRAM, open)), stderr: '' }
  w.groups['Area A'] = 'not json'
  await clock.advance(8000)
  w.groups['Area A'] = output({ ...withQs(PROGRAM, open), questions: { ...qblock(open), open_group: 'Area A', open: a } })
  await clock.advance(8000)
  expect(await allText(ui)).toContain('Should item 2 change?')
  expect(await ui.find({ type: 'Button', key: 'row:app/build:Q1' })).toBeDefined()   // Q1 waits; Q2 is the open one
  await ui.unmount()
})

// -- History ---------------------------------------------------------------------------------------------

test('History pages ten at a time, searches, and marks auto-answers', async ($, on) => {
  const done = Array.from({ length: 25 }, (_, i) => mkq(i + 1, {
    status: i % 5 === 0 ? 'assumed' : 'answered', answer: i === 7 ? 'needle answer' : `answer ${i + 1}`, answered: '2026-10-29T10:00Z',
    group: i % 2 === 0 ? 'Even' : null,
  }))
  const { ui } = await pane($, on, [withQs(PROGRAM, [], done, 25)])
  await ui.press({ key: 'tab:history' })
  expect(await allText(ui)).toContain('Page 1 of 3')
  expect((await ui.findAll({ type: 'Button' })).filter(b => b.key?.startsWith('hist:'))).toHaveLength(10)
  expect(await allText(ui)).toContain('◆ Auto')
  expect(await allText(ui)).toContain('✓ Answered')
  await ui.press({ key: 'hist-next' })
  expect(await allText(ui)).toContain('Page 2 of 3')
  expect(await buttonText(ui, 'hist-prev')).toBe('‹ Newer')
  await ui.input({ key: 'hist-search', text: 'NEEDLE' })
  expect((await ui.findAll({ type: 'Button' })).filter(b => b.key?.startsWith('hist:'))).toHaveLength(1)
  expect(await allText(ui)).not.toContain('Page ')
  await ui.press({ key: 'hist:Q8' })
  expect(await allText(ui)).toContain('→ needle answer')
  await ui.input({ key: 'hist-search', text: 'no such thing' })
  expect(await allText(ui)).toContain('No matching questions.')
  await ui.input({ key: 'hist-search', text: 'Even' })
  expect(await allText(ui)).toContain('Page 1 of 2')
  await ui.unmount()
})

// -- pure logic -----------------------------------------------------------------------------------------

test('answerOf: a typed answer, then a pick, then the recommendation, and never a default for a critical question', () => {
  const q = mkq(1)
  const d = (over: Partial<Draft>): Draft => ({ pick: null, custom: null, confirmed: false, skipped: false, group: null, answer: null, ...over })
  expect(answerOf(q, undefined)).toBe('Keep')
  expect(answerOf(q, d({ pick: 'Change' }))).toBe('Change')
  expect(answerOf(q, d({ pick: 'Change', custom: ' words ' }))).toBe('words')
  expect(answerOf(q, d({ pick: 'Gone' }))).toBe('Keep')
  expect(pickedLabel(q, d({ custom: 'words' }))).toBeNull()
  expect(answerOf(critical(3), undefined)).toBeNull()
  expect(answerOf(critical(3), d({ pick: 'Keep it' }))).toBe('Keep it')
  expect(isCritical(critical(3))).toBe(true)
  expect(isCritical(mkq(1, { reversible: 'unknown' }))).toBe(false)
  expect(answerOf(mkq(1, { options: [qopt('A', 'x'), qopt('B', 'y')] }), undefined)).toBeNull()
})

test('option notes, meta text, queue order and the next question', () => {
  expect(optionNote(qopt('A', 'does a thing'))).toBe('does a thing')
  expect(optionNote(qopt('A', 'obvious from the name', false, 'reason'))).toBe('No explanation: obvious from the name')
  expect(optionNote({ label: 'A', text: null, kind: null, recommended: false })).toBe('No explanation: not given')
  expect(metaText(mkq(1, { blocks: '5' }))).toBe('blocks step 5 · can be changed later')
  expect(metaText(mkq(1, { blocks: 'all', reversible: 'no' }))).toBe('blocks everything · cannot be undone')
  expect(metaText(mkq(1, { blocks: null as unknown as string, reversible: 'unknown' }))).toBe('blocks everything · may not be undoable')
  const dr = (confirmed: boolean, skipped = false): Draft => ({ pick: null, custom: null, confirmed, skipped, group: null, answer: confirmed ? 'x' : null })
  expect(nextInQueue(['Q1', 'Q2', 'Q3'], { Q2: dr(true) }, 'Q1')).toBe('Q3')
  expect(nextInQueue(['Q1', 'Q2', 'Q3'], { Q3: dr(false, true) }, 'Q2')).toBe('Q1')
  expect(nextInQueue(['Q1'], undefined, 'Q1')).toBeNull()
  // A listed row stays in view, a confirmed one too; a sent one only when the person went to it.
  const rows = [mkq(1), mkq(2)]
  expect(pickCurrent(rows, { Q1: dr(true) }, 'Q1')).toBe('Q1')
  expect(pickCurrent(rows, { Q1: dr(true) }, null)).toBe('Q2')
  expect(pickCurrent(rows, undefined, 'Q2')).toBe('Q2')
  expect(pickCurrent(rows, undefined, 'Q9')).toBe('Q1')
  const withSent = [mkq(1, { status: 'answered', answer: 'Keep' }), mkq(2)]
  expect(pickCurrent(withSent, undefined, 'Q1')).toBe('Q2')
  expect(pickCurrent(withSent, undefined, 'Q1', 'Q1')).toBe('Q1')
})

test('a multi-select question: toggled picks join with `|`; no preselect, no typed text, no accept, no auto', () => {
  const m = mkq(1, { multi: true, options: [qopt('A', 'x', true), qopt('B', 'y'), qopt('C', 'z')] })
  expect(isMulti(m)).toBe(true)
  expect(togglePick(null, 'A')).toBe('A')
  expect(togglePick('A', 'C')).toBe('A|C')
  expect(togglePick('A|C', 'A')).toBe('C')
  expect(togglePick('C', 'C')).toBeNull()
  expect(togglePick('A|C', 'Hold on')).toBe('Hold on')
  expect(togglePick('Hold on', 'B')).toBe('B')
  const d = (pick: string | null, custom: string | null = null): Draft => ({ pick, custom, confirmed: false, skipped: false, group: null, answer: null })
  expect(answerOf(m, d(null))).toBeNull()                 // the recommended option is not preselected
  expect(answerOf(m, d('A|C'))).toBe('A|C')
  expect(answerOf(m, d('A|Z'))).toBeNull()
  expect(answerOf(m, d('Hold on'))).toBe('Hold on')
  expect(answerOf(m, d(null, 'free text'))).toBeNull()    // orch refuses free text here
  expect(isChosen(m, d('A|C'), 'C')).toBe(true)
  expect(isChosen(m, d('A|C'), 'B')).toBe(false)
  expect(acceptable(m, undefined)).toBe(false)
  expect(autoPairs([m], undefined)).toEqual([])
})

test('answersArgv puts every answer after `--`; staleQuestion and autoPairs read their input strictly', () => {
  expect(answersArgv(false, '/o', 'a/b', [['Q1', '--x'], ['Q2', 'y z']], false))
    .toEqual(['/o', 'answers', '-t', 'a/b', '--via', 'pane', '--', 'Q1', '--x', 'Q2', 'y z'])   // a user send carries --via pane
  expect(answersArgv(true, 'C:/o', 'a/b', [['Q1', 'k']], true))
    .toEqual(['python', 'C:/o', 'answers', '-t', 'a/b', '--auto', '--as', 'orch-pane', '--', 'Q1', 'k'])   // an auto-answer never does
  expect(staleQuestion('orch: Q12 is answered, not open; nothing written')).toBe('Q12')
  expect(staleQuestion('orch: no question Q4 in /x; nothing written')).toBe('Q4')
  expect(staleQuestion('orch: boom')).toBeNull()
  const drafts: Record<string, Draft> = { Q2: { pick: 'Keep', custom: null, confirmed: false, skipped: false, group: null, answer: null } }
  expect(autoPairs([mkq(1), mkq(2), critical(3), mkq(4, { reversible: 'unknown' }), mkq(5, { detail: 'compact', options: [] })], drafts))
    .toEqual([['Q1', 'Keep']])
  expect(acceptable(mkq(1), undefined)).toBe(true)
  expect(acceptable(critical(3), undefined)).toBe(false)
  expect(acceptable(mkq(1), { Q1: { ...drafts.Q2!, confirmed: true } })).toBe(false)
})

test('historyRows keeps answered and assumed ones that match, pages are counted', () => {
  const h = [mkq(1, { status: 'answered', answer: 'yes' }), mkq(2, { status: 'withdrawn' }), mkq(3, { status: 'assumed', topic: 'Colour', answer: 'blue' })]
  expect(historyRows(h, '').map(q => q.id)).toEqual(['Q1', 'Q3'])
  expect(historyRows(h, ' COLOUR ').map(q => q.id)).toEqual(['Q3'])
  expect(historyRows(h, 'zzz')).toEqual([])
  expect([0, 1, 10, 11, 25].map(n => pageCount(n))).toEqual([1, 1, 1, 2, 3])
})

test('on Windows the answers run through python, from USERPROFILE', async ($, on) => {
  const clock = mock.clock(on, { now: NOW })
  const w = world(on, { exitCode: 0, stdout: output(withQs(PROGRAM, [mkq(1)])), stderr: '' }, { OS: 'Windows_NT', USERPROFILE: 'C:\\home\\u', HOME: '/c/home/u' })
  memStore(on)
  await start($, clock)
  const ui = await $.ui.mount(PANE60('terminal'))
  await ui.press({ key: 'send:app/build' })
  expect(w.answers).toEqual([['python', ORCH, 'answers', '-t', 'app/build', '--via', 'pane', '--', 'Q1', 'Keep']])
  await ui.unmount()
})

test('mobile draws the questions and takes picks; typed answers need an Input it does not have', async ($, on) => {
  const clock = mock.clock(on, { now: NOW })
  const w = world(on, { exitCode: 0, stdout: output(withQs(PROGRAM, [mkq(1), mkq(2)])), stderr: '' })
  memStore(on)
  await start($, clock)
  const ui = await $.ui.mount({ ...PANE, surface: 'mobile' })
  expect(await allText(ui)).toContain('Should item 1 change?')
  expect(await ui.find({ type: 'Input', key: 'app/build:Q1:own' })).toBeUndefined()
  await ui.press({ key: 'app/build:Q1:o1' })
  await ui.press({ key: 'nav-next:app/build' })
  await ui.press({ key: 'send:app/build' })
  expect(w.answers[0]).toEqual([ORCH, 'answers', '-t', 'app/build', '--via', 'pane', '--', 'Q1', 'Change', 'Q2', 'Keep'])
  await ui.unmount()
})

// -- Hold on and the full window of a long list ---------------------------------------------------------

test('Hold on closes every list of options, is never preselected, and sends the answer "Hold on"', async ($, on) => {
  const { ui, w } = await pane($, on, [withQs(PROGRAM, [mkq(1), critical(2)])])
  expect(await buttonText(ui, 'app/build:Q1:hold')).toBe('○ Hold on')
  expect(await buttonText(ui, 'app/build:Q1:o0')).toMatch(/^● Keep/)
  const keys = (await buttons(ui)).filter(k => k.startsWith('app/build:Q1:'))
  expect(keys).toEqual(['app/build:Q1:o0', 'app/build:Q1:o1', 'app/build:Q1:hold'])
  expect(await allText(ui)).toContain('Pause this question; nothing changes until you come back to it.')
  await ui.press({ key: 'app/build:Q1:hold' })
  expect(await buttonText(ui, 'app/build:Q1:hold')).toBe('● Hold on')
  expect(await buttonText(ui, 'app/build:Q1:o0')).toBe('○ Keep · Recommended')
  await ui.press({ key: 'nav-next:app/build' })
  // The critical question has Hold on too, and nothing chosen.
  expect(await buttonText(ui, 'app/build:Q2:hold')).toBe('○ Hold on')
  expect(await buttonText(ui, 'send:app/build')).toBe('Send 1 answer')
  await ui.press({ key: 'app/build:Q2:o0' })
  await ui.press({ key: 'send:app/build' })
  expect(w.answers[0]).toEqual([ORCH, 'answers', '-t', 'app/build', '--via', 'pane', '--', 'Q1', 'Hold on', 'Q2', 'Delete'])
  await ui.unmount()
})

test('Accept and auto-answer never take Hold on', async ($, on) => {
  const { ui, w } = await pane($, on, [withQs(PROGRAM, [mkq(1), mkq(2)])])
  await ui.press({ key: 'accept:app/build' })
  await ui.press({ key: 'send:app/build' })
  expect(w.answers[0]).toEqual([ORCH, 'answers', '-t', 'app/build', '--via', 'pane', '--', 'Q1', 'Keep', 'Q2', 'Keep'])
  await ui.press({ key: 'tab:more' })
  await ui.press({ key: 'opt-auto' })
  expect(JSON.stringify(w.answers)).not.toContain('Hold on')
  await ui.unmount()
})

test('a question that already has a Hold on option keeps its own, with no second row', async ($, on) => {
  const own = mkq(1, { options: [qopt('Do it', 'Does it.', true), qopt('Hold on', 'Wait for the owner.')] })
  const { ui } = await pane($, on, [withQs(PROGRAM, [own])])
  expect((await buttons(ui)).filter(k => k.endsWith(':hold'))).toEqual([])
  expect(await buttonText(ui, 'app/build:Q1:o1')).toBe('○ Hold on')
  expect(await allText(ui)).toContain('Wait for the owner.')
  expect(needsHoldRow(own)).toBe(false)
  await ui.unmount()
})

test('the options of a question past the first full ones are fetched with --question-skip', async ($, on) => {
  const full = (n: number) => mkq(n)
  const tail = (n: number) => mkq(n, { detail: 'minimal', options: [], text: `Clipped ${n}`, topic: null })
  const base = [full(1), tail(2), tail(3), tail(4)]
  const { ui, w } = await pane($, on, [withQs(PROGRAM, base)])
  // The next question lacks its options, so the first poll already asked: the window from index 1 on (orch had no answer yet).
  expect(w.groupRuns).toHaveLength(1)
  w.groups[UNG] = skip => output({ ...withQs(PROGRAM, base), questions: { ...qblock(base), open: base.map((q, i) => (i < skip ? tail(i + 1) : mkq(i + 1, { text: `Whole text ${i + 1}` }))) } })
  await ui.press({ key: 'nav-next:app/build' })
  expect(w.groupRuns[1]).toEqual([ORCH, 'status', '--json', '--cwd', '/proj', '--question-group', UNG, '--question-skip', '1'])
  expect(w.groupRuns[0]).toEqual(w.groupRuns[1])
  expect(await allText(ui)).toContain('Whole text 2')
  expect(await buttonText(ui, 'app/build:Q2:o0')).toMatch(/^● Keep/)
  expect(await allText(ui)).not.toContain('Loading the options…')
  // Q3 and Q4 came in the same window: no second fetch for them.
  await ui.press({ key: 'nav-next:app/build' })
  await ui.press({ key: 'nav-next:app/build' })
  expect(await buttonText(ui, 'app/build:Q4:o0')).toMatch(/^● Keep/)
  expect(w.groupRuns).toHaveLength(2)
  await ui.unmount()
})

test('skipFor starts the window at the first of the open and the next question that lacks options', () => {
  const full = (n: number) => mkq(n)
  const tail = (n: number) => mkq(n, { detail: 'compact', options: [] })
  const list = [full(1), full(2), tail(3), tail(4)]
  const order = ['Q1', 'Q2', 'Q3', 'Q4']
  expect(skipFor(list, order, undefined, 'Q1')).toBeNull()
  expect(skipFor(list, order, undefined, 'Q2')).toBe(2)
  expect(skipFor(list, order, undefined, 'Q3')).toBe(2)
  expect(skipFor(list, order, undefined, 'Q4')).toBe(3)
  expect(skipFor(list, order, undefined, null)).toBeNull()
  const full2 = { 'app/build\nQ3': mkq(3) }
  const t = { id: 'app/build', questions: qblock(list) } as unknown as StatusTask
  expect(openListOf(t, null, {}, full2).map(q => q.detail)).toEqual(['full', 'full', 'full', 'compact'])
  // A fetched entry of another status (the question was sent, then asked again) never stands in; visibility stays the list's.
  expect(openListOf(t, null, {}, { 'app/build\nQ3': mkq(3, { status: 'answered', answer: 'Keep' }) })[2]?.status).toBe('open')
  const revealed = { ...t, questions: qblock([full(1), mkq(3, { detail: 'compact', options: [], visibility: 'hidden' })]) } as unknown as StatusTask
  expect(openListOf(revealed, null, {}, full2)[1]).toMatchObject({ detail: 'full', visibility: 'hidden' })
})

// -- dependent questions: the pure rules ------------------------------------------------------------------

const draft = (over: Partial<Draft>): Draft => ({ pick: null, custom: null, confirmed: false, skipped: false, group: null, answer: null, ...over })
const confirmed = (answer: string) => draft({ confirmed: true, pick: answer, answer })
// Q7 `Add a limit` / `No limit`; Q8 asked when Q7 is `Add a limit`.
const limit = (over: Partial<StatusQuestion> = {}) => mkq(7, {
  topic: 'Agent message limit', options: [qopt('Add a limit', 'Stops long exchanges.', true), qopt('No limit', 'Never stops them.')], ...over,
})
const follow = (n: number, parent: number, any: string[], over: Partial<StatusQuestion> = {}) =>
  mkq(n, { show_if: [{ id: `Q${parent}`, any }], visibility: 'hidden', ...over })
const sentQ = (n: number, answer: string, over: Partial<StatusQuestion> = {}) => mkq(n, {
  status: 'answered', answer, answered: '2026-10-29T10:18Z', detail: 'history', options: [], visibility: 'shown', old_answers: [], changed: null, ...over,
})

test('paneVisibility: only a confirmed answer, the question in view, or a pick or typed text decides a follow-up', () => {
  const [q7, q8, q9] = [limit(), follow(8, 7, ['Add a limit']), follow(9, 8, ['Keep'])]
  const list = [q7, q8, q9]
  const seen = (q: StatusQuestion, drafts: Record<string, Draft> | undefined, current: string | null) => paneVisibility(q, list, drafts, current)
  // Nothing said about Q7: its recommendation counts only while it is in view.
  expect(seen(q8, undefined, null)).toBe('hidden')
  expect(seen(q8, undefined, 'Q11')).toBe('hidden')
  expect(seen(q8, undefined, 'Q7')).toBe('shown')
  // With a follow-up in view, the preselections it follows count too, so it stays listed.
  expect(seen(q8, undefined, 'Q8')).toBe('shown')
  expect(seen(q9, undefined, 'Q9')).toBe('shown')
  expect(seen(q8, { Q7: draft({ pick: 'No limit' }) }, 'Q8')).toBe('not_needed')
  expect(seen(q8, { Q7: draft({ skipped: true }) }, null)).toBe('hidden')
  expect(seen(q8, { Q7: draft({ pick: 'Add a limit' }) }, null)).toBe('shown')
  expect(seen(q8, { Q7: draft({ pick: 'No limit' }) }, null)).toBe('not_needed')
  expect(seen(q8, { Q7: draft({ custom: 'Add a limit' }) }, null)).toBe('shown')
  expect(seen(q8, { Q7: draft({ custom: 'ten, say' }) }, null)).toBe('not_needed')
  expect(seen(q8, { Q7: draft({ pick: 'Gone' }) }, null)).toBe('hidden')
  expect(seen(q8, { Q7: confirmed('Add a limit') }, 'Q9')).toBe('shown')
  expect(seen(q8, { Q7: confirmed('Hold on') }, null)).toBe('hidden')
  // A chain: a follow-up of a question that is not shown is not shown, whatever draft it kept.
  expect(seen(q9, { Q7: confirmed('Add a limit'), Q8: confirmed('Keep') }, null)).toBe('shown')
  expect(seen(q9, { Q7: confirmed('No limit'), Q8: confirmed('Keep') }, null)).toBe('not_needed')
  expect(seen(q9, { Q8: confirmed('Keep') }, null)).toBe('hidden')
  // A multi-select parent: any picked part counts.
  const multi = mkq(1, { multi: true, options: [qopt('A', 'x'), qopt('B', 'y'), qopt('C', 'z')] })
  const child = follow(2, 1, ['B'])
  expect(paneVisibility(child, [multi, child], { Q1: draft({ pick: 'A|B' }) }, null)).toBe('shown')
  expect(paneVisibility(child, [multi, child], { Q1: draft({ pick: 'A|C' }) }, null)).toBe('not_needed')
  // The CLI's word stands where no open parent is listed; a held sent parent keeps the follow-up hidden.
  const both = mkq(10, { show_if: [{ id: 'Q5', any: ['Keep'] }, { id: 'Q7', any: ['Add a limit'] }], visibility: 'hidden' })
  const picked = { Q7: confirmed('Add a limit') }
  expect(paneVisibility(both, [q7, both], picked, null, [sentQ(5, 'Keep')])).toBe('shown')
  expect(paneVisibility(both, [q7, both], picked, null, [sentQ(5, 'Hold on')])).toBe('hidden')
  expect(paneVisibility(follow(8, 5, ['Keep']), [], undefined, null, [sentQ(5, 'Hold on')])).toBe('hidden')
  expect(paneVisibility(follow(8, 7, ['x'], { visibility: 'not_needed' }), [q7], { Q7: confirmed('x') }, null)).toBe('not_needed')
  expect(paneVisibility(mkq(3), [mkq(3)], undefined, null)).toBe('shown')
})

test('navList: by number; the shown open questions, the newest five sent, their sent parents and the named ones', () => {
  // The history is newest first: Q9 down to Q2, then Q1.
  const history = [9, 8, 7, 6, 5, 4, 3, 2, 1].map(n => sentQ(n, 'Keep', n === 8 ? { show_if: [{ id: 'Q2', any: ['Keep'] }] } : {}))
  const open = [follow(12, 3, ['Keep'], { visibility: 'shown' }), mkq(11), follow(13, 11, ['Change'])]
  const ids = (pinned: (string | null)[], drafts?: Record<string, Draft>, current: string | null = null) =>
    navList(open, history, UNG, drafts, pinned, current).map(q => q.id)
  expect(ids([])).toEqual(['Q2', 'Q3', 'Q5', 'Q6', 'Q7', 'Q8', 'Q9', 'Q11', 'Q12'])
  expect(ids(['Q1', null])).toEqual(['Q1', 'Q2', 'Q3', 'Q5', 'Q6', 'Q7', 'Q8', 'Q9', 'Q11', 'Q12'])
  expect(ids([], { Q11: draft({ pick: 'Change' }) })).toContain('Q13')
  expect(ids([], undefined, 'Q11')).not.toContain('Q13')   // the preselection is `Keep`
  expect(navList([], history, 'Other group', undefined, ['Q1'], null)).toEqual([])
})

test('sendPairs takes confirmed answers and the question in view, never a follow-up they do not show; kindOf and the window', () => {
  const list = [limit(), follow(8, 7, ['Add a limit']), mkq(9)]
  const child = { Q8: confirmed('Keep') }
  expect(sendPairs(list, { Q7: draft({ pick: 'Add a limit' }), ...child })).toEqual([])
  expect(sendPairs(list, { Q7: draft({ pick: 'Add a limit' }), ...child }, list[2]!)).toEqual([['Q9', 'Keep']])
  expect(sendPairs(list, child, list[0]!)).toEqual([['Q8', 'Keep'], ['Q7', 'Add a limit']])
  // A follow-up shown only by the preselection of the question in view is not confirmed, so not sent with it.
  expect(sendPairs(list, undefined, list[0]!)).toEqual([['Q7', 'Add a limit']])
  expect(sendPairs(list, { Q7: confirmed('No limit'), ...child })).toEqual([['Q7', 'No limit']])
  expect(sendPairs([], { Q40: confirmed('x') })).toEqual([['Q40', 'x']])   // unknown here: the CLI checks it
  expect(kindOf(mkq(1), new Set(['Q1']))).toBe('ready')
  expect(kindOf(mkq(1), new Set())).toBe('open')
  expect(kindOf(sentQ(1, 'Keep'), new Set(['Q1']))).toBe('sent')
  expect(listWindow(20, 0, 6)).toEqual({ start: 0, end: 6 })
  expect(listWindow(20, 10, 6)).toEqual({ start: 7, end: 13 })
  expect(listWindow(20, 19, 6)).toEqual({ start: 14, end: 20 })
  expect(listWindow(3, 2, 6)).toEqual({ start: 0, end: 3 })
})

test('a hidden or not-needed question is neither auto-answered nor listed', () => {
  expect(autoPairs([mkq(1, { visibility: 'hidden' }), mkq(2, { visibility: 'not_needed' }), mkq(3)], undefined)).toEqual([['Q3', 'Keep']])
  expect(navList([mkq(1, { visibility: 'hidden' }), mkq(2, { visibility: 'not_needed' }), mkq(3)], [], UNG, undefined, [], null).map(q => q.id)).toEqual(['Q3'])
})

test('isLastToAsk: nothing else listed is still to ask', () => {
  expect(isLastToAsk(['Q1'], undefined, 'Q1')).toBe(true)
  expect(isLastToAsk(['Q1', 'Q2'], undefined, 'Q1')).toBe(false)
  expect(isLastToAsk(['Q1', 'Q2'], { Q2: confirmed('Keep') }, 'Q1')).toBe(true)
  expect(isLastToAsk(['Q1', 'Q2'], { Q2: draft({ skipped: true }) }, 'Q1')).toBe(true)
})

test('changeEffects names the direct follow-ups a change removes or brings back', () => {
  const q7 = sentQ(7, 'Add a limit', { options: limit().options })
  const open = [follow(8, 7, ['Add a limit'], { visibility: 'shown' }), follow(10, 8, ['Keep'])]
  expect(changeEffects(q7, 'No limit', open, [q7])).toEqual(['Choosing "No limit" removes Question 8.'])
  expect(changeEffects(q7, 'Hold on', open, [q7])).toEqual(['Choosing "Hold on" removes Question 8.'])
  expect(changeEffects(q7, 'Add a limit', open, [q7])).toEqual([])
  const gone = sentQ(7, 'No limit', { options: limit().options })
  const back = follow(8, 7, ['Add a limit'], { visibility: 'not_needed' })
  expect(changeEffects(gone, 'Add a limit', [back], [gone])).toEqual(['Choosing "Add a limit" brings back Question 8.'])
  // A second condition that does not hold keeps it away.
  const two = { ...back, show_if: [...back.show_if!, { id: 'Q5', any: ['Change'] }] }
  expect(changeEffects(gone, 'Add a limit', [two], [gone, sentQ(5, 'Keep')])).toEqual([])
  expect(changeEffects(gone, 'Add a limit', [two], [gone, sentQ(5, 'Change')])).toHaveLength(1)
  // An answered follow-up is removed too.
  expect(changeEffects(q7, 'No limit', [], [q7, sentQ(8, '20', { show_if: [{ id: 'Q7', any: ['Add a limit'] }] })]))
    .toEqual(['Choosing "No limit" removes Question 8.'])
})

test('asksBecause, the change answer, its argv and wake text, a stale change and the full entry of a sent question', () => {
  const q8 = follow(8, 7, ['Add a limit', 'Both'])
  expect(asksBecause(q8, [q8], [sentQ(7, 'Add a limit')], undefined, null)).toBe('Asked because you chose "Add a limit" in Question 7.')
  expect(asksBecause(q8, [limit(), q8], [], { Q7: draft({ pick: 'Add a limit' }) }, null)).toBe('Asked because you chose "Add a limit" in Question 7.')
  expect(asksBecause(mkq(1), [], [], undefined, null)).toBeNull()
  const q = limit({ status: 'answered', answer: 'Add a limit' })
  expect(changeAnswerOf(q, undefined)).toBeNull()
  expect(changeAnswerOf(q, { pick: 'No limit', custom: null })).toBe('No limit')
  expect(changeAnswerOf(q, { pick: 'No limit', custom: ' my words ' })).toBe('my words')
  expect(differs(q, 'Add a limit')).toBe(false)
  expect(differs(q, 'No limit')).toBe(true)
  const multi = mkq(1, { multi: true, status: 'answered', answer: 'A|B' })
  expect(differs(multi, 'B|A')).toBe(false)
  expect(differs(multi, 'B')).toBe(true)
  expect(changeArgv(false, '/o', 'a/b', 'Q7', '--x y')).toEqual(['/o', 'answer', '-t', 'a/b', '--change', '--via', 'pane', '--', 'Q7', '--x y'])
  expect(changeArgv(true, 'C:/o', 'a/b', 'Q7', 'k')[0]).toBe('python')
  expect(CHANGE_WAKE_TEXT('Q7')).toBe('orch-pane: the user changed the answer to Q7. Run `orch checkpoint` and follow SKILL.md § Checkpoints and questions on changed answers.')
  expect(staleChange('orch: Q7 is open: answer it without --change')).toBe('Q7')
  expect(staleChange('orch: no question Q7 in /x/questions.md')).toBe('Q7')
  expect(staleChange('orch: unchanged; nothing written')).toBeNull()
  const listed = sentQ(7, 'Add a limit')
  const full = { ...listed, detail: 'full' as const, options: limit().options }
  expect(sentEntry(listed, full).options).toHaveLength(2)
  expect(sentEntry(listed, undefined)).toBe(listed)
  expect(sentEntry({ ...listed, changed: '2026-10-29T10:40Z' }, full).options).toEqual([])   // a stale fetch is not used
})

// -- dependent questions: in the pane ----------------------------------------------------------------------

// Q7 preselects `No limit`, so nothing is revealed until the person picks; Q9 has nothing preselected.
const chain = () => [
  limit({ options: [qopt('Add a limit', 'Stops long exchanges.'), qopt('No limit', 'Never stops them.', true)] }),
  follow(8, 7, ['Add a limit'], { topic: 'Message limit' }),
  mkq(9, { topic: 'Idle time', options: [qopt('30 minutes', 'Soon.'), qopt('2 hours', 'Late.')] }),
]
const listed = async (ui: Ui) => (await buttons(ui)).filter(k => k.startsWith('row:')).map(k => k.split(':')[2])
const draftsKept = (store: Map<string, unknown>) => (store.get('drafts') as Record<string, Record<string, Draft>> | undefined)?.['app/build'] ?? {}

test('a pick reveals a follow-up at once, unpicking hides it and keeps its answer, and both go in one Send', async ($, on) => {
  const { ui, w, store } = await pane($, on, [withQs(PROGRAM, chain())])
  expect(await listed(ui)).toEqual(['Q7', 'Q9'])
  expect(await allText(ui)).toContain('1 of 2')
  await ui.press({ key: 'app/build:Q7:o0' })
  expect(await listed(ui)).toEqual(['Q7', 'Q8', 'Q9'])
  expect(await allText(ui)).toContain('1 of 3')
  expect(await allText(ui)).toContain('── Needs you · 1 ready to send, 2 open ')
  expect(await allText(ui)).not.toContain('Asked because')
  await ui.press({ key: 'nav-next:app/build' })
  expect(await allText(ui)).toContain('Question 8: Message limit')
  expect(await allText(ui)).toContain('Asked because you chose "Add a limit" in Question 7.')
  await ui.press({ key: 'app/build:Q8:o1' })
  expect(await buttonText(ui, 'send:app/build')).toBe('Send 2 answers')
  await ui.press({ key: 'nav-prev:app/build' })
  await ui.press({ key: 'app/build:Q7:o1' })
  expect(await listed(ui)).toEqual(['Q7', 'Q9'])
  expect(draftsKept(store).Q8?.answer).toBe('Change')
  expect(await buttonText(ui, 'send:app/build')).toBe('Send 1 answer')
  await ui.press({ key: 'app/build:Q7:o0' })
  expect(await buttonText(ui, 'row:app/build:Q8')).toMatch(/ready to send$/)
  expect(await buttonText(ui, 'send:app/build')).toBe('Send 2 answers')
  await ui.press({ key: 'send:app/build' })
  expect(w.answers).toEqual([[ORCH, 'answers', '-t', 'app/build', '--via', 'pane', '--', 'Q7', 'Add a limit', 'Q8', 'Change']])
  expect(w.wakes).toEqual([WAKE_TEXT])
  await ui.unmount()
})

test('a clicked parent counts when its follow-up is opened from the list, which confirms nothing itself', async ($, on) => {
  const { ui, w, store } = await pane($, on, [withQs(PROGRAM, chain())])
  await ui.press({ key: 'app/build:Q7:o0' })
  await ui.press({ key: 'row:app/build:Q8' })
  expect(draftsKept(store).Q8).toBeUndefined()
  expect(await allText(ui)).toContain('Question 8: Message limit')
  expect(await allText(ui)).not.toContain('Confirm Question 7')
  expect(await buttonText(ui, 'send:app/build')).toBe('Send 1 answer')
  await ui.press({ key: 'app/build:Q8:o0' })
  expect(await buttonText(ui, 'send:app/build')).toBe('Send 2 answers')
  await ui.press({ key: 'send:app/build' })
  expect(w.answers[0]?.slice(-4)).toEqual(['Q7', 'Add a limit', 'Q8', 'Keep'])
  await ui.unmount()
})

test('a follow-up of an unconfirmed answer says which question to confirm', async ($, on) => {
  const seed = { drafts: { 'app/build': { Q7: draft({ pick: 'Add a limit', group: UNG }) } } }
  const { ui, store } = await pane($, on, [withQs(PROGRAM, chain())], seed)
  await ui.press({ key: 'row:app/build:Q9' })
  await ui.press({ key: 'row:app/build:Q8' })
  expect(draftsKept(store).Q7?.confirmed).toBe(false)
  // Its own click counts, but cannot go without the parent's.
  await ui.press({ key: 'app/build:Q8:o1' })
  expect(await allText(ui)).toContain('Confirm Question 7 first (a click or Next)')
  expect(await allText(ui)).not.toContain('Choose an option first')
  expect(await buttonText(ui, 'row:app/build:Q8')).toMatch(/open$/)
  expect(await buttonText(ui, 'send:app/build')).toBeUndefined()
  await ui.unmount()
})

test('a follow-up revealed only by an unconfirmed pick is not sent, and keeps its draft', async ($, on) => {
  const seed = { drafts: { 'app/build': { Q7: draft({ pick: 'Add a limit', group: UNG }), Q8: { ...confirmed('Keep'), group: UNG } } } }
  const { ui, w, store } = await pane($, on, [withQs(PROGRAM, chain())], seed)
  await ui.press({ key: 'row:app/build:Q9' })
  await ui.press({ key: 'app/build:Q9:o0' })
  expect(await buttonText(ui, 'row:app/build:Q8')).toMatch(/open$/)
  expect(await buttonText(ui, 'send:app/build')).toBe('Send 1 answer')
  await ui.press({ key: 'send:app/build' })
  expect(w.answers[0]).toEqual([ORCH, 'answers', '-t', 'app/build', '--via', 'pane', '--', 'Q9', '30 minutes'])
  expect(draftsKept(store).Q8?.answer).toBe('Keep')
  await ui.unmount()
})

test('a row press to a follow-up of a preselection keeps it listed and confirms nothing', async ($, on) => {
  const open = [limit(), follow(8, 7, ['Add a limit']), mkq(9)]
  const { ui, w, store } = await pane($, on, [withQs(PROGRAM, open)])
  await ui.press({ key: 'row:app/build:Q8' })
  expect(await allText(ui)).toContain('Should item 8 change?')
  expect(await allText(ui)).toContain('Asked because you chose "Add a limit" in Question 7.')
  expect(draftsKept(store).Q7).toBeUndefined()
  expect(await allText(ui)).toContain('Confirm Question 7 first (a click or Next)')
  expect(await buttonText(ui, 'send:app/build')).toBeUndefined()
  // Previous back to Q7 leaves Q8 untouched too.
  await ui.press({ key: 'nav-prev:app/build' })
  expect(draftsKept(store).Q8).toBeUndefined()
  expect(w.answers).toEqual([])
  await ui.unmount()
})

test('a preselection is not sent while others are open until it is clicked or Next confirms it', async ($, on) => {
  const { ui, w, store } = await pane($, on, [withQs(PROGRAM, [mkq(1), mkq(2), mkq(3)])])
  expect(await buttonText(ui, 'send:app/build')).toBeUndefined()
  expect(await buttonText(ui, 'row:app/build:Q1')).toMatch(/open$/)
  expect(await allText(ui)).toContain('Next › or a click on an option confirms it')
  expect(await allText(ui)).not.toContain('Choose an option first')
  // A click on the recommended option itself counts at once.
  await ui.press({ key: 'app/build:Q1:o0' })
  expect(await buttonText(ui, 'row:app/build:Q1')).toMatch(/ready to send$/)
  expect(await buttonText(ui, 'send:app/build')).toBe('Send 1 answer')
  await ui.press({ key: 'nav-next:app/build' })
  // Previous from an untouched question does not confirm its preselection.
  await ui.press({ key: 'nav-prev:app/build' })
  expect(draftsKept(store).Q2).toBeUndefined()
  await ui.press({ key: 'send:app/build' })
  expect(w.answers).toEqual([[ORCH, 'answers', '-t', 'app/build', '--via', 'pane', '--', 'Q1', 'Keep']])
  await ui.unmount()
})

test('a submitted typed answer counts at once, text taken back leaves the clicked option, and Skip takes it back', async ($, on) => {
  const { ui, store } = await pane($, on, [withQs(PROGRAM, [mkq(1), mkq(2), mkq(3)])])
  await ui.input({ key: 'app/build:Q1:own', text: 'my words' })
  expect(await buttonText(ui, 'row:app/build:Q1')).toMatch(/ready to send$/)
  expect(draftsKept(store).Q1?.answer).toBe('my words')
  await ui.input({ key: 'app/build:Q1:own', text: '  ' })
  expect(draftsKept(store).Q1?.confirmed).toBe(false)
  expect(await buttonText(ui, 'send:app/build')).toBeUndefined()
  await ui.press({ key: 'app/build:Q1:o1' })
  await ui.input({ key: 'app/build:Q1:own', text: 'other words' })
  await ui.input({ key: 'app/build:Q1:own', text: '' })
  expect(draftsKept(store).Q1).toMatchObject({ confirmed: true, custom: null, answer: 'Change' })
  expect(await buttonText(ui, 'send:app/build')).toBe('Send 1 answer')
  await ui.press({ key: 'skip:app/build' })
  expect(draftsKept(store).Q1?.confirmed).toBe(false)
  expect(await buttonText(ui, 'row:app/build:Q1')).toMatch(/skipped$/)
  expect(await buttonText(ui, 'send:app/build')).toBeUndefined()
  await ui.unmount()
})

test('a skipped typed answer is confirmed by submitting it again, and the hint says so', async ($, on) => {
  const { ui, store } = await pane($, on, [withQs(PROGRAM, [mkq(1), mkq(2), mkq(3)])])
  // Off the last row: type, skip, come back.
  await ui.input({ key: 'app/build:Q1:own', text: 'first words' })
  await ui.press({ key: 'skip:app/build' })
  await ui.press({ key: 'row:app/build:Q1' })
  expect(await allText(ui)).toContain('Next ›, or use, confirms it')
  await ui.press({ key: 'skip:app/build' })
  // The same on the last row.
  await ui.press({ key: 'row:app/build:Q3' })
  await ui.input({ key: 'app/build:Q3:own', text: 'my words' })
  await ui.press({ key: 'skip:app/build' })
  await ui.press({ key: 'row:app/build:Q3' })
  expect(await allText(ui)).toContain('Press use to confirm your answer')
  expect(await allText(ui)).not.toContain('Click an option to confirm it')
  expect(draftsKept(store).Q3?.confirmed).toBe(false)
  await ui.input({ key: 'app/build:Q3:own', text: 'my words' })
  expect(draftsKept(store).Q3).toMatchObject({ confirmed: true, answer: 'my words' })
  await ui.unmount()
})

test('a multi-select question counts its ticked set at once; unticking the last box takes it out; a box replaces Hold on', async ($, on) => {
  const multi = mkq(1, { multi: true, options: [qopt('A', 'x'), qopt('B', 'y'), qopt('C', 'z')] })
  const { ui, w, store } = await pane($, on, [withQs(PROGRAM, [multi, mkq(2)])])
  const ready = async () => /ready to send$/.test((await buttonText(ui, 'row:app/build:Q1')) ?? '')
  expect(await ready()).toBe(false)
  await ui.press({ key: 'app/build:Q1:o0' })
  expect(await ready()).toBe(true)
  expect(await buttonText(ui, 'send:app/build')).toBe('Send 1 answer')
  await ui.press({ key: 'app/build:Q1:o2' })
  expect(draftsKept(store).Q1).toMatchObject({ confirmed: true, answer: 'A|C' })
  await ui.press({ key: 'app/build:Q1:o0' })
  await ui.press({ key: 'app/build:Q1:o2' })
  expect(draftsKept(store).Q1).toMatchObject({ confirmed: false, answer: null })
  expect(await ready()).toBe(false)
  expect(await buttonText(ui, 'send:app/build')).toBeUndefined()
  await ui.press({ key: 'app/build:Q1:hold' })
  expect(draftsKept(store).Q1).toMatchObject({ confirmed: true, answer: 'Hold on' })
  await ui.press({ key: 'app/build:Q1:o0' })
  await ui.press({ key: 'app/build:Q1:o2' })
  expect(await buttonText(ui, 'send:app/build')).toBe('Send 1 answer')
  await ui.press({ key: 'send:app/build' })
  expect(w.answers).toEqual([[ORCH, 'answers', '-t', 'app/build', '--via', 'pane', '--', 'Q1', 'A|C']])
  await ui.unmount()
})

test('on the last row with others open a preselection needs a click; Previous does not confirm it', async ($, on) => {
  const { ui, store } = await pane($, on, [withQs(PROGRAM, [mkq(1), mkq(2), mkq(3)])])
  await ui.press({ key: 'row:app/build:Q3' })
  expect(await allText(ui)).toContain('Click an option to confirm it')
  await ui.press({ key: 'nav-prev:app/build' })
  expect(draftsKept(store).Q3).toBeUndefined()
  await ui.press({ key: 'row:app/build:Q3' })
  await ui.press({ key: 'app/build:Q3:o1' })
  expect(draftsKept(store).Q3?.confirmed).toBe(true)
  expect(await buttonText(ui, 'send:app/build')).toBe('Send 1 answer')
  await ui.unmount()
})

test('the last open question takes its preselected answer with Send, skipped ones left open', async ($, on) => {
  const { ui, w } = await pane($, on, [withQs(PROGRAM, [mkq(1), mkq(2)])])
  await ui.press({ key: 'skip:app/build' })
  expect(await buttonText(ui, 'row:app/build:Q2')).toMatch(/ready to send$/)
  expect(await buttonText(ui, 'send:app/build')).toBe('Send 1 answer')
  await ui.press({ key: 'send:app/build' })
  expect(w.answers).toEqual([[ORCH, 'answers', '-t', 'app/build', '--via', 'pane', '--', 'Q2', 'Keep']])
  await ui.unmount()
})

test('Previous is absent on the first row and Next on the last; a row press does not un-confirm', async ($, on) => {
  const { ui, store } = await pane($, on, [withQs(PROGRAM, [mkq(1), mkq(2), mkq(3)])])
  expect(await buttonText(ui, 'nav-prev:app/build')).toBeUndefined()
  await ui.press({ key: 'nav-next:app/build' })
  expect(await buttonText(ui, 'nav-prev:app/build')).toBe('‹ Previous')
  await ui.press({ key: 'nav-next:app/build' })
  expect(await allText(ui)).toContain('3 of 3')
  expect(await buttonText(ui, 'nav-next:app/build')).toBeUndefined()
  await ui.press({ key: 'row:app/build:Q1' })
  expect(draftsKept(store).Q1?.confirmed).toBe(true)
  expect(await buttonText(ui, 'row:app/build:Q1')).toMatch(/ready to send$/)
  // A new click replaces the confirmed answer and stays confirmed.
  await ui.press({ key: 'app/build:Q1:o1' })
  expect(draftsKept(store).Q1).toMatchObject({ confirmed: true, answer: 'Change' })
  await ui.unmount()
})

test('list and nav rows are one computed line each, ordered by number, the sent one with its answer', async ($, on) => {
  const long = mkq(9, { topic: 'A very long topic that cannot possibly fit on one row of the card at all' })
  const history = [sentQ(7, 'A very long answer that cannot possibly fit beside its topic either', { topic: 'Agent message limit' })]
  const { ui } = await pane($, on, [withQs(PROGRAM, [long, mkq(8)], history, 1)])
  expect(await listed(ui)).toEqual(['Q7', 'Q8', 'Q9'])
  for (const n of [7, 8, 9]) expect((await buttonText(ui, `row:app/build:Q${n}`))?.length).toBe(54)
  expect(await buttonText(ui, 'row:app/build:Q7')).toMatch(/^✓ 7 +Agent message limit +A very long.*… +sent$/)
  expect(await buttonText(ui, 'row:app/build:Q9')).toMatch(/^○ 9 +A very long.*… +open$/)
  await ui.unmount()
})

test('a hidden or not-needed question is never in view, counted, accepted or auto-answered', async ($, on) => {
  const open = [
    mkq(7, { options: [qopt('A', 'x'), qopt('B', 'y')] }), follow(8, 7, ['A']), mkq(9),
    follow(10, 5, ['Keep'], { visibility: 'not_needed' }),
  ]
  const { ui, w } = await pane($, on, [withQs(PROGRAM, open)])
  expect(await listed(ui)).toEqual(['Q7', 'Q9'])
  expect(await allText(ui)).toContain('2 open')
  expect(await buttonText(ui, 'accept:app/build')).toBe('Accept all recommended (1)')
  await ui.press({ key: 'accept:app/build' })
  await ui.press({ key: 'send:app/build' })
  expect(w.answers[0]).toEqual([ORCH, 'answers', '-t', 'app/build', '--via', 'pane', '--', 'Q9', 'Keep'])
  await ui.press({ key: 'tab:more' })
  await ui.press({ key: 'opt-auto' })
  expect(JSON.stringify(w.answers.slice(1))).not.toMatch(/Q8|Q10/)
  await ui.unmount()
})

test('a draft of a question the CLI says is not needed is dropped by a poll', async ($, on) => {
  const seed = { drafts: { 'app/build': { Q8: { ...confirmed('Keep'), group: UNG } } } }
  const { ui, store } = await pane($, on, [withQs(PROGRAM, [follow(8, 5, ['x'], { visibility: 'not_needed' }), mkq(9)])], seed)
  expect(store.get('drafts')).toEqual({})
  await ui.unmount()
})

test('a Send after a restart checks another group\'s draft against that group\'s list first', async ($, on) => {
  const a = [mkq(1, { group: 'Area A' })]
  const b = [mkq(2, { group: 'Area B', options: [qopt('A', 'x'), qopt('B', 'y')] }), follow(3, 2, ['A'], { group: 'Area B' })]
  const seed = { drafts: { 'app/build': { Q3: { ...confirmed('Keep'), group: 'Area B' } } } }
  const { ui, w } = await pane($, on, [withQs(PROGRAM, [...a, ...b])], seed)
  w.groups['Area B'] = output({ ...withQs(PROGRAM, [...a, ...b]), questions: { ...qblock([...a, ...b]), open_group: 'Area B', open: b } })
  await ui.press({ key: 'send:app/build' })
  expect(w.groupRuns.at(-1)).toEqual([ORCH, 'status', '--json', '--cwd', '/proj', '--question-group', 'Area B'])
  expect(w.answers[0]).toEqual([ORCH, 'answers', '-t', 'app/build', '--via', 'pane', '--', 'Q1', 'Keep'])
  await ui.unmount()
})

test('a question that returns shows its earlier answer above the options', async ($, on) => {
  const again = follow(8, 7, ['Keep'], { visibility: 'shown', old_answers: [{ answer: 'Change', at: '2026-10-29T10:00Z', until: '2026-10-29T10:20Z', via: 'pane', void: 'Q7 changed' }] })
  const { ui } = await pane($, on, [withQs(PROGRAM, [again], [sentQ(7, 'Keep')], 1)])
  const all = await drawnRows(ui)
  const at = all.findIndex(r => r === 'Earlier answer: "Change"')
  expect(at).toBeGreaterThan(0)
  expect(all.slice(at).findIndex(r => /^● Keep/.test(r))).toBeGreaterThan(0)
  await ui.unmount()
})

// -- changing a sent answer --------------------------------------------------------------------------------

const Q7_OPTIONS = limit().options
const q7Sent = (answer: string, over: Partial<StatusQuestion> = {}) => sentQ(7, answer, { topic: 'Agent message limit', ...over })
const q7Full = (answer: string, over: Partial<StatusQuestion> = {}) => q7Sent(answer, { detail: 'full', options: Q7_OPTIONS, ...over })
const extraOut = (t: object, e: StatusQuestion) => output({ ...t, questions: { ...(t as { questions: object }).questions, extra: [e] } })

// A task with Q7 sent, its follow-up Q8 open and Q9.
const changing = (over: object = {}) => withQs({ ...PROGRAM, ...over }, [follow(8, 7, ['Add a limit'], { visibility: 'shown' }), mkq(9)], [q7Sent('Add a limit')], 1)

async function changePane($: Engine, on: On, over: object = {}, seed: Record<string, unknown> = {}) {
  const p = await pane($, on, [changing(over)], seed)
  p.w.ids = extraOut(changing(over), q7Full('Add a limit'))
  return p
}

test('a sent question shows the change view: options fetched by id, the preview, Change answer only for another pick', async ($, on) => {
  const { ui, w, store } = await changePane($, on)
  w.ids = undefined
  await ui.press({ key: 'nav-prev:app/build' })
  expect(await allText(ui)).toContain('Loading the options…')
  w.ids = extraOut(changing(), q7Full('Add a limit'))
  await ui.press({ key: 'nav-next:app/build' })
  await ui.press({ key: 'nav-prev:app/build' })
  expect(w.idRuns.at(-1)).toEqual([ORCH, 'status', '--json', '--cwd', '/proj', '--question-ids', 'Q7'])
  const text = await allText(ui)
  expect(text).toContain('Question 7: Agent message limit')
  expect(text).toContain('sent 12m ago')
  expect(text).toContain('The agent may already have acted on this answer.')
  expect(text).toContain('Choosing "No limit" removes Question 8.')
  expect(await buttonText(ui, 'chg:app/build:Q7:o0')).toMatch(/^● Add a limit +your answer$/)
  expect(await buttonText(ui, 'chg:app/build:Q7:o1')).toBe('○ No limit')
  expect(await buttonText(ui, 'chg:app/build:Q7:o2')).toBe('○ Hold on')
  expect(await buttonText(ui, 'chg-send:app/build')).toBeUndefined()
  expect(await buttonText(ui, 'chg-keep:app/build')).toBe('Keep it')
  expect(await buttonText(ui, 'send:app/build')).toBeUndefined()
  await ui.press({ key: 'chg:app/build:Q7:o1' })
  expect(await buttonText(ui, 'chg:app/build:Q7:o1')).toBe('● No limit')
  expect(await buttonText(ui, 'chg:app/build:Q7:o0')).toMatch(/^○ Add a limit +your answer$/)
  expect(await buttonText(ui, 'chg-send:app/build')).toBe('Change answer')
  expect(draftsKept(store).Q7).toBeUndefined()   // a change pick is never a draft
  await ui.press({ key: 'chg:app/build:Q7:o0' })
  expect(await buttonText(ui, 'chg-send:app/build')).toBeUndefined()
  await ui.press({ key: 'chg:app/build:Q7:o1' })
  await ui.press({ key: 'chg-keep:app/build' })
  // Keep it forgets the pick and moves to the next row.
  expect(await allText(ui)).toContain('Question 8:')
  await ui.press({ key: 'nav-prev:app/build' })
  expect(await buttonText(ui, 'chg-send:app/build')).toBeUndefined()
  expect(w.changes).toEqual([])
  await ui.unmount()
})

test('the change view leaves out an earlier answer equal to the one in force, and keeps the others', async ($, on) => {
  const old = (answer: string) => ({ answer, at: '2026-10-29T10:00Z', until: '2026-10-29T10:10Z', via: 'pane', void: null })
  const sent = q7Sent('Add a limit', { detail: 'full', options: Q7_OPTIONS, old_answers: [old('No limit'), old('Add a limit')] })
  const { ui } = await pane($, on, [withQs(PROGRAM, [mkq(9)], [sent], 1)])
  await ui.press({ key: 'nav-prev:app/build' })
  const text = await allText(ui)
  expect(text).toContain('Earlier answer: "No limit"')
  expect(text).not.toContain('Earlier answer: "Add a limit"')
  await ui.unmount()
})

test('Change answer runs `orch answer --change`, refetches and wakes once with the fixed text', async ($, on) => {
  const { ui, w } = await changePane($, on)
  const after = withQs(PROGRAM, [follow(8, 7, ['Add a limit'], { visibility: 'not_needed' }), mkq(9)], [q7Sent('No limit', { answered: '2026-10-29T10:30Z', changed: '2026-10-29T10:30Z' })], 1)
  w.onChange = () => {
    w.result = { exitCode: 0, stdout: output(after), stderr: '' }
    w.ids = extraOut(after, q7Full('No limit', { answered: '2026-10-29T10:30Z', changed: '2026-10-29T10:30Z' }))
  }
  await ui.press({ key: 'nav-prev:app/build' })
  await ui.press({ key: 'chg:app/build:Q7:o1' })
  await ui.press({ key: 'chg-send:app/build' })
  expect(w.changes).toEqual([[ORCH, 'answer', '-t', 'app/build', '--change', '--via', 'pane', '--', 'Q7', 'No limit']])
  expect(w.answers).toEqual([])
  expect(w.wakes).toEqual([CHANGE_WAKE_TEXT('Q7')])
  expect(w.toasts.join(' ')).toContain('answer changed')
  // The view stays on Q7 with the new answer; Q8 is gone and would come back.
  expect(await buttonText(ui, 'chg:app/build:Q7:o1')).toMatch(/^● No limit +your answer$/)
  expect(await buttonText(ui, 'chg-send:app/build')).toBeUndefined()
  expect(await listed(ui)).toEqual(['Q7', 'Q9'])
  expect(await allText(ui)).toContain('Choosing "Add a limit" brings back Question 8.')
  await ui.unmount()
})

test('with Compact, then send on, a change compacts and then wakes', async ($, on) => {
  const { ui, w } = await changePane($, on, { running: { roles: [], last_spawn: null } })
  await ui.press({ key: 'tab:more' })
  await ui.press({ key: 'opt-compact-send' })
  await ui.press({ key: 'nav-prev:app/build' })
  await ui.press({ key: 'chg:app/build:Q7:o1' })
  await ui.press({ key: 'chg-send:app/build' })
  expect(w.order).toEqual(['change', 'compact', 'wake'])
  await ui.unmount()
})

test('a failed change wakes nobody and keeps the pick; a question open again drops it', async ($, on) => {
  const { ui, w } = await changePane($, on)
  await ui.press({ key: 'nav-prev:app/build' })
  await ui.press({ key: 'chg:app/build:Q7:o1' })
  w.changed = { exitCode: 1, stdout: '', stderr: 'orch: boom\nmore' }
  await ui.press({ key: 'chg-send:app/build' })
  expect(w.wakes).toEqual([])
  expect(await allText(ui)).toContain('orch answer failed: orch: boom')
  expect(await buttonText(ui, 'chg-send:app/build')).toBe('Change answer')
  w.changed = { exitCode: 1, stdout: '', stderr: 'orch: Q7 is open: answer it without --change' }
  await ui.press({ key: 'chg-send:app/build' })
  expect(await allText(ui)).toContain('The change for Q7 was dropped.')
  expect(await buttonText(ui, 'chg-send:app/build')).toBeUndefined()
  await ui.unmount()
})

test('a change for another folder\'s task says so and neither wakes nor compacts', async ($, on) => {
  const other = { ...OTHER, in_cwd: false }
  const task = withQs(other, [mkq(9)], [q7Sent('Add a limit')], 1)
  const { ui, w } = await pane($, on, [task])
  w.ids = extraOut(task, q7Full('Add a limit'))
  await ui.press({ key: 'tab:more' })
  await ui.press({ key: 'opt-compact-send' })
  await ui.press({ key: 'scope' })
  await ui.press({ key: 'task:other/fix' })
  await ui.press({ key: 'nav-prev:other/fix' })
  await ui.press({ key: 'chg:other/fix:Q7:o1' })
  await ui.press({ key: 'chg-send:other/fix' })
  expect(w.changes).toHaveLength(1)
  expect(w.wakes).toEqual([])
  expect(w.compacts).toEqual([])
  expect(w.toasts.join(' ')).toContain("answer changed; that task's session reads it at its next checkpoint")
  await ui.unmount()
})

test('History\'s Change answer opens the change view even with nothing open, and Keep it closes it', async ($, on) => {
  const task = withQs(PROGRAM, [], [q7Sent('Add a limit')], 1)
  const { ui, w } = await pane($, on, [task])
  w.ids = extraOut(task, q7Full('Add a limit'))
  expect(await allText(ui)).not.toContain('Needs you')
  await ui.press({ key: 'task:app/build' })   // folded: the press opens it too
  await ui.press({ key: 'tab:history' })
  expect(await buttonText(ui, 'hist-change:Q7')).toBe('Change answer')
  await ui.press({ key: 'hist-change:Q7' })
  expect(await allText(ui)).toContain('── Needs you ─')
  expect(await buttonText(ui, 'chg:app/build:Q7:o0')).toMatch(/your answer$/)
  expect(await listed(ui)).toEqual(['Q7'])
  await ui.press({ key: 'chg-keep:app/build' })
  expect(await allText(ui)).not.toContain('Needs you')
  await ui.unmount()
})

test('History\'s Change answer lists an old sent question that is past the newest five', async ($, on) => {
  const history = [6, 5, 4, 3, 2, 1].map(n => sentQ(n, 'Keep'))
  const task = withQs(PROGRAM, [mkq(9)], history, 6)
  const { ui, w } = await pane($, on, [task])
  w.ids = extraOut(task, sentQ(1, 'Keep', { detail: 'full', options: mkq(1).options }))
  expect(await listed(ui)).toEqual(['Q2', 'Q3', 'Q4', 'Q5', 'Q6', 'Q9'])
  await ui.press({ key: 'tab:history' })
  await ui.press({ key: 'hist-change:Q1' })
  expect(await allText(ui)).toContain('Question 1: Item 1')
  expect(await buttonText(ui, 'row:app/build:Q1')).toBeDefined()
  expect(await allText(ui)).toContain('1 of 7')
  await ui.unmount()
})

test('a multi-select change starts from the sent set, and the same set is no change', async ($, on) => {
  const options = [qopt('A', 'x'), qopt('B', 'y'), qopt('C', 'z')]
  const sent = sentQ(7, 'A|B', { multi: true, detail: 'full', options })
  const { ui, w } = await pane($, on, [withQs(PROGRAM, [mkq(9)], [sent], 1)])
  await ui.press({ key: 'nav-prev:app/build' })
  expect(await buttonText(ui, 'chg:app/build:Q7:o0')).toMatch(/^☑ A +your answer$/)
  await ui.press({ key: 'chg:app/build:Q7:o0' })
  await ui.press({ key: 'chg:app/build:Q7:o0' })
  expect(await buttonText(ui, 'chg-send:app/build')).toBeUndefined()
  await ui.press({ key: 'chg:app/build:Q7:o2' })
  await ui.press({ key: 'chg-send:app/build' })
  expect(w.changes[0]?.slice(-2)).toEqual(['Q7', 'B|A|C'])
  await ui.unmount()
})

test('a sent question the person went to stays after a poll; an open one answered elsewhere gives way', async ($, on) => {
  const { ui, w, clock } = await changePane($, on)
  await ui.press({ key: 'nav-prev:app/build' })
  await clock.advance(8000)
  expect(await allText(ui)).toContain('The agent may already have acted')
  await ui.press({ key: 'row:app/build:Q9' })
  expect(await allText(ui)).toContain('Question 9:')
  // Q9 is answered elsewhere: it does not take the screen as a sent one. Q8 is confirmed, so only Send is left.
  w.result = { exitCode: 0, stdout: output(withQs(PROGRAM, [follow(8, 7, ['Add a limit'], { visibility: 'shown' })], [sentQ(9, 'Keep'), q7Sent('Add a limit')], 2)), stderr: '' }
  await clock.advance(8000)
  expect(await allText(ui)).not.toContain('Question 9:')
  expect(await allText(ui)).not.toContain('The agent may already have acted')
  expect(await buttonText(ui, 'send:app/build')).toBe('Send 1 answer')
  await ui.unmount()
})

// -- requested compaction ---------------------------------------------------------------------------------

const IDLE_PROGRAM = { ...PROGRAM, running: { roles: [], last_spawn: null } }
const TURN = { answer: '', durationMs: 1, isAborted: false, turnId: 't1', reason: 'answer' } as const
const askCompact = ($: Engine, instructions?: string) =>
  $.tool.call({ tool: COMPACT_TOOL_FULL, ...(instructions === undefined ? {} : { instructions }) })
const endTurn = async ($: Engine, clock: MockClock, extra: Record<string, unknown> = {}) => {
  await $.turn.complete({ ...TURN, ...extra } as typeof TURN)
  await clock.settle()
}

test('the compaction and fresh-start tools are registered at session start', async ($, on) => {
  const { w } = await pane($, on, [IDLE_PROGRAM])
  expect(w.tools).toEqual(['compact_when_idle', 'fresh_when_idle'])
  expect(COMPACT_TOOL_FULL).toBe('mcp__orch__compact_when_idle')
})

test('a request made while nothing runs compacts once, when the turn ends, with the caller\'s instructions, then wakes the agent', async ($, on) => {
  const { w, clock } = await pane($, on, [IDLE_PROGRAM])
  const r = await askCompact($, 'keep the plan and step 7')
  expect(String(r.result ?? '')).toContain('Compaction requested')
  // Not during the turn.
  expect(w.compacts).toEqual([])
  await endTurn($, clock)
  expect(w.compacts).toEqual(['keep the plan and step 7'])
  expect(w.wakes).toEqual([COMPACT_WAKE_TEXT])
  expect(COMPACT_WAKE_TEXT).not.toContain('keep the plan')
  expect(w.order).toEqual(['compact', 'wake'])
  // At most once per request.
  await endTurn($, clock)
  await endTurn($, clock)
  expect(w.compacts).toHaveLength(1)
  expect(w.wakes).toHaveLength(1)
})

test('two calls in one turn make one request', async ($, on) => {
  const { w, clock } = await pane($, on, [IDLE_PROGRAM])
  await askCompact($, 'first')
  const again = await askCompact($)
  expect(String(again.result ?? '')).toContain('already requested')
  await endTurn($, clock)
  expect(w.compacts).toEqual(['first'])
})

test('the tool refuses, with a reason, while a subagent runs or a spawn has not returned', async ($, on) => {
  const { w, clock } = await pane($, on, [PROGRAM])
  const refused = await askCompact($, 'x')
  expect(refused.deny ?? '').toContain('a subagent is running (implementer; task app/build)')
  expect(refused.deny ?? '').toContain('Ask again at a checkpoint')
  await endTurn($, clock)
  expect(w.compacts).toEqual([])
  expect(w.wakes).toEqual([])

  // A spawn recorded and not returned, with no role row yet: mid-spawn.
  const spawning = { ...PROGRAM, running: { roles: [], last_spawn: { ...PROGRAM.running.last_spawn, returned: false } } }
  w.result = { exitCode: 0, stdout: output(spawning), stderr: '' }
  const mid = await askCompact($)
  expect(mid.deny ?? '').toContain('implementer was spawned and has not returned (task app/build)')
  await endTurn($, clock)
  expect(w.compacts).toEqual([])
})

test('tasks of other folders do not hold a compaction back', async ($, on) => {
  const { w, clock } = await pane($, on, [IDLE_PROGRAM, { ...PROGRAM, id: 'other/run', in_cwd: false }])
  const r = await askCompact($)
  expect(r.deny).toBeUndefined()
  await endTurn($, clock)
  expect(w.compacts).toHaveLength(1)
})

test('an unreadable orch status refuses too', async ($, on) => {
  const { w } = await pane($, on, [IDLE_PROGRAM])
  w.result = { exitCode: 1, stdout: '', stderr: 'orch: broken' }
  expect((await askCompact($)).deny ?? '').toContain('orch status failed: orch: broken')
})

test('a request is dropped, with a toast, when something started running before the turn ended', async ($, on) => {
  const { w, clock } = await pane($, on, [IDLE_PROGRAM])
  await askCompact($)
  w.result = { exitCode: 0, stdout: output(PROGRAM), stderr: '' }
  await endTurn($, clock)
  expect(w.compacts).toEqual([])
  expect(w.wakes).toEqual([])
  // Dropped, not kept for later.
  w.result = { exitCode: 0, stdout: output(IDLE_PROGRAM), stderr: '' }
  await endTurn($, clock)
  expect(w.compacts).toEqual([])
})

test('a subagent\'s turn does not run the request', async ($, on) => {
  const { w, clock } = await pane($, on, [IDLE_PROGRAM])
  await askCompact($)
  await endTurn($, clock, { agentId: 'a1' })
  expect(w.compacts).toEqual([])
  await endTurn($, clock)
  expect(w.compacts).toHaveLength(1)
})

test('while the turn still runs the compaction is retried a second apart, and then runs once', async ($, on) => {
  const { w, clock } = await pane($, on, [IDLE_PROGRAM])
  await askCompact($, 'plan')
  w.compactFails = 2
  await $.turn.complete(TURN)
  await clock.settle()
  expect(w.compacts).toEqual([])
  await clock.advance(1000)
  expect(w.compacts).toEqual([])
  await clock.advance(1000)
  expect(w.compacts).toEqual(['plan'])
  expect(w.wakes).toEqual([COMPACT_WAKE_TEXT])
})

test('a compaction that never gets through is not retried until the model asks again', async ($, on) => {
  const { w, clock } = await pane($, on, [IDLE_PROGRAM])
  await askCompact($)
  w.compactFails = 99
  await $.turn.complete(TURN)
  await clock.advance(6000)
  expect(w.compacts).toEqual([])
  expect(w.wakes).toEqual([])
  w.compactFails = 0
  await endTurn($, clock)
  expect(w.compacts).toEqual([])
  await askCompact($)
  await endTurn($, clock)
  expect(w.compacts).toHaveLength(1)
})

test('every retry checks again that nothing runs, and stops when an agent was spawned meanwhile', async ($, on) => {
  const { w, clock } = await pane($, on, [IDLE_PROGRAM])
  await askCompact($, 'plan')
  w.compactFails = 1
  await $.turn.complete(TURN)
  await clock.settle()
  expect(w.compacts).toEqual([])
  // The orchestrator spawned an agent and ended its turn while the first attempt waited.
  w.result = { exitCode: 0, stdout: output(PROGRAM), stderr: '' }
  const before = w.runs.length
  await clock.advance(1000)
  expect(w.runs.length).toBeGreaterThan(before)
  expect(w.compacts).toEqual([])
  expect(w.wakes).toEqual([])
})

test('Compact, then send: off by default; on, the answers land, the conversation compacts, then the agent is woken', async ($, on) => {
  const { ui, w, store } = await pane($, on, [withQs(IDLE_PROGRAM, [mkq(1)])])
  await ui.press({ key: 'send:app/build' })
  expect(w.compacts).toEqual([])
  expect(w.order).toEqual(['answers', 'wake'])

  w.result = { exitCode: 0, stdout: output(withQs(IDLE_PROGRAM, [mkq(2)])), stderr: '' }
  await ui.press({ key: 'tab:more' })
  expect(await buttonText(ui, 'opt-compact-send')).toMatch(/^\[ \] Compact, then send/)
  await ui.press({ key: 'opt-compact-send' })
  expect(store.get('opt:compact-send')).toBe(true)
  w.order.length = 0
  await ui.press({ key: 'send:app/build' })
  expect(w.order).toEqual(['answers', 'compact', 'wake'])
  expect(w.compacts[0]).toContain('read them back with `orch`')
  expect(w.wakes).toEqual([WAKE_TEXT, WAKE_TEXT])
  await ui.unmount()
})

test('Offer Mythos security reviews: off by default, read from `orch setting get`, a press runs `orch setting set`', async ($, on) => {
  const { ui, w } = await pane($, on, [PROGRAM])
  // Read at the session start; nothing in $.store holds it.
  expect(w.settingRuns[0]).toEqual([ORCH, 'setting', 'get', 'mythos_review'])
  await ui.press({ key: 'tab:more' })
  expect(await buttonText(ui, 'opt-mythos')).toMatch(/^\[ \] Offer Mythos security reviews/)
  await ui.press({ key: 'opt-mythos' })
  expect(w.settingRuns.some(r => r.join(' ') === `${ORCH} setting set mythos_review on`)).toBe(true)
  expect(w.mythos).toBe('on')
  expect(await buttonText(ui, 'opt-mythos')).toMatch(/^\[x\] Offer Mythos security reviews/)
  await ui.press({ key: 'opt-mythos' })
  expect(w.settingRuns.some(r => r.join(' ') === `${ORCH} setting set mythos_review off`)).toBe(true)
  expect(w.mythos).toBe('off')
  expect(await buttonText(ui, 'opt-mythos')).toMatch(/^\[ \] /)
  await ui.unmount()
})

test('Offer Mythos security reviews: the box shows the CLI value (a change made elsewhere, a refused write)', async ($, on) => {
  const { ui, w } = await pane($, on, [PROGRAM])
  w.mythos = 'on'                                   // changed from a terminal, after the session start
  await ui.press({ key: 'tab:more' })
  expect(await buttonText(ui, 'opt-mythos')).toMatch(/^\[x\] /)
  w.settingRefuses = true                           // the write fails: the box keeps what the CLI says
  await ui.press({ key: 'opt-mythos' })
  expect(w.mythos).toBe('on')
  expect(await buttonText(ui, 'opt-mythos')).toMatch(/^\[x\] /)
  await ui.unmount()
})

test('Keep agent docs out of repos: the box shows `orch setting get agent_docs`, a press runs `orch docs enable|disable` and shows its last line', async ($, on) => {
  const { ui, w } = await pane($, on, [PROGRAM])
  expect(w.settingRuns[0]).toEqual([ORCH, 'setting', 'get', 'mythos_review'])
  expect(w.settingRuns.some(r => r.join(' ') === `${ORCH} setting get agent_docs`)).toBe(true)
  await ui.press({ key: 'tab:more' })
  expect(await buttonText(ui, 'opt-agent-docs')).toMatch(/^\[ \] Keep agent docs out of repos/)
  await ui.press({ key: 'opt-agent-docs' })
  expect(w.docsRuns).toEqual([[ORCH, 'docs', 'enable']])
  expect(w.agentDocs).toBe('on')
  const on1 = await buttonText(ui, 'opt-agent-docs')
  expect(on1).toMatch(/^\[x\] Keep agent docs out of repos/)
  expect(await allText(ui)).toContain('orch docs enable: done')
  w.docsOut = 'orch docs disable: done'
  await ui.press({ key: 'opt-agent-docs' })
  expect(w.docsRuns[1]).toEqual([ORCH, 'docs', 'disable'])
  expect(w.agentDocs).toBe('off')
  expect(await buttonText(ui, 'opt-agent-docs')).toMatch(/^\[ \] /)
  await ui.unmount()
})

test('Keep agent docs out of repos: a changed value is picked up on opening More, a failed command shows its message and leaves the box as the CLI has it', async ($, on) => {
  const { ui, w } = await pane($, on, [PROGRAM])
  w.agentDocs = 'on'                                // enabled from a terminal after the session start
  await ui.press({ key: 'tab:more' })
  expect(await buttonText(ui, 'opt-agent-docs')).toMatch(/^\[x\] /)
  w.docsFails = true
  await ui.press({ key: 'opt-agent-docs' })
  expect(w.docsRuns).toEqual([[ORCH, 'docs', 'disable']])
  expect(w.agentDocs).toBe('on')
  expect(await buttonText(ui, 'opt-agent-docs')).toMatch(/^\[x\] /)
  expect(await allText(ui)).toContain('orch: could not write the hooks')
  await ui.unmount()
})

test('memoryStateOf reads the CLI status: the local file decides, other sources and the live check go to the note, anything else is null', () => {
  const rep = (local: string, glob: string, live: string) => JSON.stringify({
    settings: [{ source: 'project local', value: local }, { source: 'project shared', value: 'no file' }, { source: 'global', value: glob }],
    live: { state: live },
  })
  expect(memoryStateOf(rep('false', 'unset', 'verified off'))).toEqual({ off: true, note: 'live check: verified off' })
  expect(memoryStateOf(rep('unset', 'false', 'not yet verified'))).toEqual({ off: false, note: 'also off in: global; live check: not yet verified' })
  expect(memoryStateOf('not json')).toBeNull()
  expect(memoryStateOf('{}')).toBeNull()
})

test('Auto-memory off for this project: read from `orch memory status --json`, a press runs auto-off / auto-on for the cwd', async ($, on) => {
  const { ui, w } = await pane($, on, [PROGRAM])
  await ui.press({ key: 'tab:more' })
  expect(w.memoryRuns[0]).toEqual([ORCH, 'memory', 'status', '--json', '--project', '/proj'])
  expect(await buttonText(ui, 'opt-memory-off')).toMatch(/^\[ \] Auto-memory off for this project/)
  await ui.press({ key: 'opt-memory-off' })
  expect(w.memoryRuns.some(r => r.join(' ') === `${ORCH} memory auto-off --project /proj`)).toBe(true)
  expect(w.memoryLocal).toBe('false')
  expect(await buttonText(ui, 'opt-memory-off')).toMatch(/^\[x\] Auto-memory off for this project/)
  await ui.press({ key: 'opt-memory-off' })
  expect(w.memoryRuns.some(r => r.join(' ') === `${ORCH} memory auto-on --project /proj`)).toBe(true)
  expect(w.memoryLocal).toBe('unset')
  expect(await buttonText(ui, 'opt-memory-off')).toMatch(/^\[ \] /)
  // The global switch is never run from the pane.
  expect(w.memoryRuns.some(r => r.includes('--global'))).toBe(false)
  await ui.unmount()
})

test('Auto-memory off for this project: the box shows the CLI value (a refused write, the global file), and nothing changes without a press', async ($, on) => {
  const { ui, w } = await pane($, on, [PROGRAM])
  w.memoryGlobal = 'false'
  w.memoryRefuses = true
  await ui.press({ key: 'tab:more' })
  expect(await buttonText(ui, 'opt-memory-off')).toMatch(/^\[ \] /)       // the global file alone does not tick the project row
  expect(w.memoryRuns.every(r => r[2] === 'status')).toBe(true)         // opening More only reads
  await ui.press({ key: 'opt-memory-off' })
  expect(w.memoryLocal).toBe('unset')
  expect(await buttonText(ui, 'opt-memory-off')).toMatch(/^\[ \] /)       // the write failed: the box keeps what the CLI says
  await ui.unmount()
})

// ---- Doctor ----------------------------------------------------------------------------------------------------------

const chk = (id: string, status: 'ok' | 'warn' | 'fail', over: object = {}) => ({
  id, area: 'index', status, title: `Title ${id}`, detail: `detail ${id}`, fix: { kind: 'none', text: '' }, ...over,
})
const report = (checks: object[], over: object = {}) => JSON.stringify({
  schema: 1, repo: '/proj', checks, counts: { ok: 0, warn: 0, fail: 0 }, ...over,
})
const MIXED = report([
  chk('ok.one', 'ok'),
  chk('warn.manual', 'warn', { fix: { kind: 'manual', text: 'run the manual thing' } }),
  chk('fail.auto', 'fail', { fix: { kind: 'auto', text: 'create the folders' } }),
  chk('ok.two', 'ok'),
])

test('parseDoctor reads schema 1 with a checks array only; doctorCouldNot says why a run gave nothing', () => {
  expect(parseDoctor(MIXED)?.checks.length).toBe(4)
  expect(parseDoctor('not json')).toBeNull()
  expect(parseDoctor('{}')).toBeNull()
  expect(parseDoctor(JSON.stringify({ schema: 2, checks: [] }))).toBeNull()
  expect(parseDoctor(JSON.stringify({ schema: 1, checks: 'x' }))).toBeNull()
  expect(doctorCouldNot(1, '\n  orch: --repo /x is not a folder\nmore')).toBe('orch doctor could not run: orch: --repo /x is not a folder')
  expect(doctorCouldNot(3, '')).toBe('orch doctor could not run: exit 3')
  const r = parseDoctor(MIXED) as DoctorReport
  expect(doctorProblems(r).map(c => c.id)).toEqual(['warn.manual', 'fail.auto'])
  expect(doctorAutoCount(r)).toBe(1)
  expect(doctorUnfixed({ ...r, fixed: [{ id: 'a', result: 'done', detail: '' }, { id: 'b', result: 'failed', detail: 'x' }] }).map(f => f.id)).toEqual(['b'])
})

test('Doctor: nothing runs at start, on a poll or when More opens; a press runs `orch doctor --json --repo <cwd>`', async ($, on) => {
  const { ui, w, clock } = await pane($, on, [PROGRAM])
  w.doctor = { exitCode: 0, stdout: report([chk('a', 'ok')]), stderr: '' }
  await ui.press({ key: 'tab:more' })
  await clock.advance(8000 * 3)
  expect(w.doctorRuns).toEqual([])
  expect(await buttonText(ui, 'act-doctor')).toBe('Run orch doctor')
  await ui.press({ key: 'act-doctor' })
  expect(w.doctorRuns.map(r => r.argv)).toEqual([[ORCH, 'doctor', '--json', '--repo', '/proj']])
  expect(w.doctorRuns[0]?.timeoutMs).toBe(60000)
  await clock.advance(8000 * 3)
  expect(w.doctorRuns.length).toBe(1)
  await ui.unmount()
})

test('Doctor on Windows runs through python', async ($, on) => {
  const clock = mock.clock(on, { now: NOW })
  const w = world(on, { exitCode: 0, stdout: output(PROGRAM), stderr: '' }, { OS: 'Windows_NT', USERPROFILE: 'C:\\home\\u', HOME: '/c/home/u' })
  memStore(on, {})
  await start($, clock)
  const ui = await $.ui.mount(PANE60('terminal'))
  w.doctor = { exitCode: 0, stdout: report([chk('a', 'ok')]), stderr: '' }
  await ui.press({ key: 'tab:more' })
  await ui.press({ key: 'act-doctor' })
  expect(w.doctorRuns.map(r => r.argv)).toEqual([['python', ORCH, 'doctor', '--json', '--repo', '/proj']])
  await ui.unmount()
})

test('Doctor shows problems only: ok checks are absent, warn and fail carry their fix text, an auto fix gets a Fix N row', async ($, on) => {
  const { ui, w } = await pane($, on, [PROGRAM])
  w.doctor = { exitCode: 2, stdout: MIXED, stderr: '' }      // exit 2 with a report is a normal result
  await ui.press({ key: 'tab:more' })
  await ui.press({ key: 'act-doctor' })
  const text = await allText(ui)
  expect(text).toContain('Doctor')
  expect(text).toContain('! Title warn.manual: detail warn.manual')
  expect(text).toContain('run the manual thing')
  expect(text).toContain('✗ Title fail.auto: detail fail.auto')
  expect(text).toContain('create the folders')
  expect(text).not.toContain('Title ok.one')
  expect(text).not.toContain('all 4 checks passed')
  expect(await buttonText(ui, 'act-doctor-fix')).toBe('Fix 1 automatically')
  const warnRow = (await ui.findAll({ type: 'Text', text: /Title warn\.manual/ }))[0]
  const failRow = (await ui.findAll({ type: 'Text', text: /Title fail\.auto/ }))[0]
  expect(warnRow?.props?.color).toBe('warning')
  expect(failRow?.props?.color).toBe('error')
  await ui.unmount()
})

test('Doctor with no problems shows one success line and no fix row; manual-only problems offer no fix row either', async ($, on) => {
  const { ui, w } = await pane($, on, [PROGRAM])
  w.doctor = { exitCode: 0, stdout: report([chk('a', 'ok'), chk('b', 'ok'), chk('c', 'ok')]), stderr: '' }
  await ui.press({ key: 'tab:more' })
  await ui.press({ key: 'act-doctor' })
  expect(await allText(ui)).toContain('all 3 checks passed')
  expect(await buttonText(ui, 'act-doctor-fix')).toBeUndefined()
  w.doctor = { exitCode: 0, stdout: report([chk('a', 'warn', { fix: { kind: 'manual', text: 'by hand' } })]), stderr: '' }
  await ui.press({ key: 'act-doctor' })
  const text = await allText(ui)
  expect(text).not.toContain('all 1 checks passed')
  expect(text).toContain('by hand')
  expect(await buttonText(ui, 'act-doctor-fix')).toBeUndefined()
  await ui.unmount()
})

test('Doctor Fix N automatically runs `--fix`, draws the new report and a line for each fix that failed or was skipped', async ($, on) => {
  const { ui, w } = await pane($, on, [PROGRAM])
  w.doctor = { exitCode: 2, stdout: MIXED, stderr: '' }
  w.doctorFixed = {
    exitCode: 2, stderr: '',
    stdout: report([chk('still', 'fail', { fix: { kind: 'manual', text: 'by hand now' } })], {
      fixed: [{ id: 'install.data', result: 'done', detail: 'created x' }, { id: 'index.binary', result: 'failed', detail: 'failed: checksum' },
        { id: 'index.marker', result: 'skipped', detail: 'a rebuild holds the marker (live)' }],
    }),
  }
  await ui.press({ key: 'tab:more' })
  await ui.press({ key: 'act-doctor' })
  await ui.press({ key: 'act-doctor-fix' })
  expect(w.doctorRuns.map(r => r.argv)).toEqual([
    [ORCH, 'doctor', '--json', '--repo', '/proj'],
    [ORCH, 'doctor', '--fix', '--json', '--repo', '/proj'],
  ])
  expect(w.doctorRuns.map(r => r.timeoutMs)).toEqual([60000, 330000])
  const text = await allText(ui)
  expect(text).toContain('✗ Title still: detail still')
  expect(text).toContain('fix index.binary failed: failed: checksum')
  expect(text).toContain('fix index.marker skipped: a rebuild holds the marker (live)')
  expect(text).not.toContain('install.data')
  expect(text).not.toContain('Title fail.auto')
  expect(await buttonText(ui, 'act-doctor-fix')).toBeUndefined()      // the new report has nothing auto-fixable
  await ui.unmount()
})

test('Doctor: output that is not a report, or a run that fails, shows one could-not-run line', async ($, on) => {
  const { ui, w } = await pane($, on, [PROGRAM])
  await ui.press({ key: 'tab:more' })
  w.doctor = { exitCode: 0, stdout: 'garbage', stderr: '' }
  await ui.press({ key: 'act-doctor' })
  expect(await allText(ui)).toContain('orch doctor could not run: exit 0')
  w.doctor = { exitCode: 1, stdout: '', stderr: 'orch: --repo /x is not a folder\n' }
  await ui.press({ key: 'act-doctor' })
  const text = await allText(ui)
  expect(text).toContain('orch doctor could not run: orch: --repo /x is not a folder')
  expect(text).not.toContain('exit 0')
  w.doctor = { exitCode: 3, stdout: report([chk('a', 'ok')]), stderr: 'orch: internal error: X' }   // a valid report under another exit code is not trusted
  await ui.press({ key: 'act-doctor' })
  expect(await allText(ui)).toContain('orch doctor could not run: orch: internal error: X')
  await ui.unmount()
})

test('Doctor: while it runs the row reads Running orch doctor… and a second press does nothing', async ($, on) => {
  const { ui, w } = await pane($, on, [PROGRAM])
  let release = () => {}
  w.doctorHang = new Promise<void>(r => { release = r })
  w.doctor = { exitCode: 0, stdout: report([chk('a', 'ok')]), stderr: '' }
  await ui.press({ key: 'tab:more' })
  const first = ui.press({ key: 'act-doctor' })
  await new Promise(r => setTimeout(r, 20))
  expect(await buttonText(ui, 'act-doctor')).toBe('Running orch doctor…')
  await ui.press({ key: 'act-doctor' })
  expect(w.doctorRuns.length).toBe(1)
  release()
  await first
  expect(await buttonText(ui, 'act-doctor')).toBe('Run orch doctor')
  expect(await allText(ui)).toContain('all 1 checks passed')
  expect(w.doctorRuns.length).toBe(1)
  await ui.unmount()
})

test('Move memory to orch lessons: a press submits the one fixed prompt that names the orch:memory skill', async ($, on) => {
  const { ui, w } = await pane($, on, [PROGRAM])
  await ui.press({ key: 'tab:more' })
  expect(w.wakes).toEqual([])
  await ui.press({ key: 'act-memory-move' })
  expect(w.wakes).toEqual([MEMORY_PROMPT])
  expect(MEMORY_PROMPT).toContain('orch:memory')
  expect(w.memoryRuns.every(r => r[2] === 'status')).toBe(true)         // the pane itself changes nothing
  await ui.unmount()
})

test('the More tab has an orch-ui section with the formatter settings (the old /orch:ui pane is gone), drawn only while More is open', async ($, on) => {
  const { ui, store } = await pane($, on, [PROGRAM], { 'opt:format-model': 'sonnet' })
  expect(await buttonText(ui, 'opt-format')).toBeUndefined()
  await ui.press({ key: 'tab:more' })
  expect((await ui.findAll({ type: 'Text' })).some(t => t.text.startsWith('── orch-ui ─'))).toBe(true)
  expect(await buttonText(ui, 'opt-format')).toBe('[ ] Format replies')
  expect(await buttonText(ui, 'opt-format-trigger')).toBe('Format trigger: marked')
  expect(await buttonText(ui, 'opt-format-model')).toBe('Format model: sonnet')
  expect(await buttonText(ui, 'opt-format-billing')).toBe('Format billing: API key')       // the default
  expect(await buttonText(ui, 'opt-format-key')).toBe('Format API key: ANTHROPIC_API_KEY')   // the key row only while billing is api
  await ui.press({ key: 'opt-format' })
  expect(store.get('opt:format')).toBe(true)                           // same storage as before the move
  expect(await buttonText(ui, 'opt-format')).toBe('[x] Format replies')
  await ui.press({ key: 'opt-format-billing' })
  expect(store.get('opt:format-billing')).toBe('subscription')
  expect(await buttonText(ui, 'opt-format-key')).toBeUndefined()
  await ui.press({ key: 'tab:more' })                                  // folded again: the section is gone with it
  expect(await buttonText(ui, 'opt-format')).toBeUndefined()
  await ui.unmount()
})

test('Compact, then send skips the compaction while an agent runs, and still sends and wakes', async ($, on) => {
  const { ui, w } = await pane($, on, [withQs(PROGRAM, [mkq(1)])])
  await ui.press({ key: 'tab:more' })
  await ui.press({ key: 'opt-compact-send' })
  await ui.press({ key: 'send:app/build' })
  expect(w.compacts).toEqual([])
  expect(w.order).toEqual(['answers', 'wake'])
  await ui.unmount()
})

test('Compact, then send does not compact when the answers failed', async ($, on) => {
  const { ui, w } = await pane($, on, [withQs(IDLE_PROGRAM, [mkq(1)])])
  await ui.press({ key: 'tab:more' })
  await ui.press({ key: 'opt-compact-send' })
  w.answered = { exitCode: 1, stdout: '', stderr: 'orch: boom' }
  await ui.press({ key: 'send:app/build' })
  expect(w.compacts).toEqual([])
  expect(w.wakes).toEqual([])
  await ui.unmount()
})

test('busyReason names the running roles, a spawn that has not returned, and ignores other folders', () => {
  const spawn = { ts: 't', role: 'planner', agent: 'orch-planner', tier: 'opus/high', steps: null, milestone: null, returned: false }
  expect(busyReason([task({ running: { roles: [{ role: 'implementer', state: 'in_progress', step: null, note: null }, { role: 'code-reviewer', state: 'in_progress', step: null, note: null }], last_spawn: null } })]))
    .toBe('a subagent is running (implementer, code-reviewer; task r/t)')
  expect(busyReason([task({ running: { roles: [], last_spawn: spawn } })])).toBe('planner was spawned and has not returned (task r/t)')
  expect(busyReason([task({ running: { roles: [], last_spawn: { ...spawn, returned: true } } })])).toBeNull()
  expect(busyReason([task({ in_cwd: false, running: { roles: [], last_spawn: spawn } })])).toBeNull()
  expect(busyReason([])).toBeNull()
})

// -- this session's task first ------------------------------------------------------------------------------

const MINE = { ...OTHER, id: 'elsewhere/drive', repo: 'elsewhere', slug: 'drive', in_cwd: false, this_session: true, updated: '2026-10-29T10:25Z' }
const SESSION_ID = 'sess-1'
const statusRun = (w: World) => w.runs.find(r => r.includes('status') && !r.includes('--question-group'))

test('this session\'s task in another repo is shown first, open, with its open questions', async ($, on) => {
  on('session.id', () => ({ value: SESSION_ID }))
  const clock = mock.clock(on, { now: NOW })
  const w = world(on, { exitCode: 0, stdout: output(PROGRAM, withQs(MINE, [mkq(1)])), stderr: '' })
  await start($, clock)
  expect(statusRun(w)).toEqual([ORCH, 'status', '--json', '--cwd', '/proj', '--session', SESSION_ID])
  const ui = await $.ui.mount(PANE60('terminal'))
  const heads = (await ui.findAll({ type: 'Button' })).map(b => b.key ?? '').filter(k => k.startsWith('task:'))
  expect(heads).toEqual(['task:elsewhere/drive', 'task:app/build'])
  const text = await allText(ui)
  expect(await ui.find({ type: 'Text', text: /^━━ THIS SESSION ━+$/ })).toBeDefined()
  expect(await ui.find({ type: 'Text', text: /^━━ ALSO IN THIS REPO ━+$/ })).toBeDefined()
  expect(text).toContain('Should item 1 change?')
  // The count of tasks elsewhere leaves this session's task out.
  expect((await ui.find({ type: 'Button', key: 'scope' }))?.text).toBe('[this repo]')
  await ui.unmount()
})

test('a task that is this session\'s and in this folder appears once, under this session', async ($, on) => {
  on('session.id', () => ({ value: SESSION_ID }))
  const clock = mock.clock(on, { now: NOW })
  world(on, { exitCode: 0, stdout: output({ ...PROGRAM, this_session: true }), stderr: '' })
  await start($, clock)
  const ui = await $.ui.mount(PANE60('terminal'))
  const heads = (await ui.findAll({ type: 'Button' })).map(b => b.key ?? '').filter(k => k.startsWith('task:'))
  expect(heads).toEqual(['task:app/build'])
  const text = await allText(ui)
  expect(text).toContain('THIS SESSION')
  expect(text).not.toContain('THIS REPO')
  await ui.unmount()
})

test('with an older orch (no this_session) or no session id the pane is as before', async ($, on) => {
  on('session.id', () => { throw new Error('no session id') })
  const clock = mock.clock(on, { now: NOW })
  const w = world(on, { exitCode: 0, stdout: OUTPUT, stderr: '' })
  await start($, clock)
  expect(w.runs).toEqual([[ORCH, 'status', '--json', '--cwd', '/proj']])
  const ui = await $.ui.mount(PANE60('terminal'))
  const text = await allText(ui)
  expect(text).not.toContain('THIS SESSION')
  // No session section: the repo's heading is plain `THIS REPO`.
  expect(await ui.find({ type: 'Text', text: /^━━ THIS REPO ━+$/ })).toBeDefined()
  expect((await ui.find({ type: 'Button', key: 'scope' }))?.text).toBe('[this repo · 1 elsewhere]')
  expect(await ui.find({ type: 'Button', key: 'task:other/fix' })).toBeUndefined()
  await ui.unmount()
})

// The mock's refusal is the real one: `<plugin>/bin/orch status --json --session x` on an orch without the flag
// prints `orch: unrecognized argument '--session'` and exits 1.
test('an id but an older orch that rejects --session: run again without it, the folder\'s tasks still show', async ($, on) => {
  on('session.id', () => ({ value: SESSION_ID }))
  const clock = mock.clock(on, { now: NOW })
  const w = world(on)
  w.refuseSession = true
  await start($, clock)
  expect(w.runs).toEqual([[ORCH, 'status', '--json', '--cwd', '/proj', '--session', SESSION_ID], [ORCH, 'status', '--json', '--cwd', '/proj']])
  const ui = await $.ui.mount(PANE60('terminal'))
  const text = await allText(ui)
  expect(text).not.toContain('THIS SESSION')
  expect(text).not.toContain('failed')
  expect((await ui.find({ type: 'Button', key: 'scope' }))?.text).toBe('[this repo · 1 elsewhere]')
  // The refusal is remembered: the next fetch goes straight to the plain command.
  w.runs.length = 0
  await clock.advance(8000)
  expect(w.runs.length).toBeGreaterThan(0)
  expect(w.runs.every(r => !r.includes('--session'))).toBe(true)
  await ui.unmount()
})

test('an id and an orch that fails for another reason: no retry, the error shows', async ($, on) => {
  on('session.id', () => ({ value: SESSION_ID }))
  const clock = mock.clock(on, { now: NOW })
  const w = world(on, { exitCode: 1, stdout: '', stderr: 'orch: boom' })
  await start($, clock)
  expect(w.runs).toEqual([[ORCH, 'status', '--json', '--cwd', '/proj', '--session', SESSION_ID]])
})

test('this session\'s task comes first with all tasks shown, newest first, and other tasks follow', async ($, on) => {
  on('session.id', () => ({ value: SESSION_ID }))
  const clock = mock.clock(on, { now: NOW })
  const older = { ...MINE, id: 'x/old', slug: 'old', updated: '2026-10-29T09:00Z' }
  world(on, { exitCode: 0, stdout: output(OTHER, older, PROGRAM, MINE), stderr: '' })
  await start($, clock)
  const ui = await $.ui.mount(PANE60('terminal'))
  await ui.press({ key: 'scope' })
  const heads = (await ui.findAll({ type: 'Button' })).map(b => b.key ?? '').filter(k => k.startsWith('task:'))
  expect(heads).toEqual(['task:elsewhere/drive', 'task:x/old', 'task:other/fix', 'task:app/build'])
  expect(await ui.find({ type: 'Text', text: /^━━ OTHER TASKS ━+$/ })).toBeDefined()
  await ui.unmount()
})

test('splitScope and isMine: the session group, the folder group, never both', () => {
  const [a, b, c, d] = [
    task({ id: 'a', in_cwd: true }), task({ id: 'b', in_cwd: false, this_session: true, updated: '2026-10-29T10:10Z' }),
    task({ id: 'c', in_cwd: true, this_session: true, updated: '2026-10-29T10:20Z' }), task({ id: 'd', in_cwd: false, this_session: false }),
  ]
  const s = splitScope([a, b, c, d], false, T0)
  expect(s.session.map(t => t.id)).toEqual(['c', 'b'])
  expect(s.rest.map(t => t.id)).toEqual(['a'])
  expect(splitScope([a, b, c, d], true, T0).rest.map(t => t.id)).toEqual(['a', 'd'])
  expect([a, b, c, d].map(isMine)).toEqual([true, true, true, false])
  expect(isMine(task({ in_cwd: false }))).toBe(false)
  expect(splitScope([a, d], false, T0)).toEqual({ session: [], rest: [a] })
})

// -- the layout: sections, cards, dividers and gaps ----------------------------------------------------------

type Drawn = { type: string; props?: Record<string, unknown>; children?: unknown[] }

const textOf = (node: unknown): string => {
  if (typeof node === 'string') return node
  const el = node as Drawn
  const kids = (el.children ?? []).map(textOf).join('')
  return kids || String(el.props?.label ?? '')
}

// The drawn tree as the rows it takes: '' for a blank row, `╭` and `╰` around a bordered Box. No widths, no wrapping.
function rows(node: unknown): string[] {
  if (typeof node === 'string') return [node]
  const el = node as Drawn
  const p = el.props ?? {}
  if (el.type !== 'Box') return [textOf(el).trim() === '' ? '' : textOf(el)]
  const parts = (el.children ?? []).filter(k => k !== null && k !== false && k !== undefined).map(rows)
  const gap = Array<string>(Number(p.rowGap ?? 0)).fill('')
  let body = p.flexDirection === 'column' || parts.length === 1
    ? parts.flatMap((r, i) => (i > 0 ? [...gap, ...r] : r))
    : [parts.map(r => r.join(' ')).join(' ')]
  if (p.borderStyle) body = ['╭', ...body, '╰']
  return [...Array<string>(Number(p.marginTop ?? 0)).fill(''), ...body, ...Array<string>(Number(p.marginBottom ?? 0)).fill('')]
}
const drawnRows = async (ui: { drawn: () => Promise<unknown> }) => rows(await ui.drawn())
// The blank rows right after row `i`.
const blanksAfter = (all: string[], i: number) => all.slice(i + 1).findIndex(r => r !== '')

const TWO_ROLES = {
  ...PROGRAM, this_session: true,
  running: { ...PROGRAM.running, roles: ['implementer', 'code-reviewer'].map(role => ({ role, state: 'in_progress', step: null, note: null })) },
}
const FOLDED = { ...OTHER, in_cwd: true }

async function layoutPane($: Engine, on: On, tasks: object[]) {
  on('session.id', () => ({ value: SESSION_ID }))
  const clock = mock.clock(on, { now: NOW })
  world(on, { exitCode: 0, stdout: output(...tasks), stderr: '' })
  memStore(on)
  await start($, clock)
  return $.ui.mount(PANE60('terminal'))
}

test('an open task is one card: header, goal, facts, bars, then Needs you, Task agents, Milestones and Steps', async ($, on) => {
  const ui = await layoutPane($, on, [withQs(TWO_ROLES, [mkq(1)]), FOLDED])
  const all = await drawnRows(ui)
  const top = all.indexOf('╭')
  const card = all.slice(top, all.indexOf('╰', top) + 1)
  // One border opens and closes the whole task: no second panel inside or beside it.
  expect(card.filter(r => r === '╭')).toHaveLength(1)
  expect(all.filter(r => r === '╭')).toHaveLength(3) // this task, the folded one, the tabs
  expect(card[1]).toMatch(/^▾ build/)
  expect(card[2]).toBe('')
  expect(card[3]).toBe('▸ build the app')
  expect(card[4]).toBe('app · standard · roadmap · M2 (two)')
  expect(card[5]).toBe('')
  expect(card[6]).toMatch(/^Overall /)
  expect(card[7]).toMatch(/^Steps /)
  const dividers = card.flatMap((r, i) => (r.startsWith('── ') ? [{ r, i }] : []))
  expect(dividers.map(d => d.r.replace(/ ─+$/, ''))).toEqual(
    ['── Needs you · 1 ready to send', '── Task agents · 2 running', '── Milestones · 1/3', '── Steps (M2) · 1/2'])
  for (const d of dividers) {
    expect(d.r).toHaveLength(56)
    expect(card[d.i - 1]).toBe('')
    expect(card[d.i - 2]).not.toBe('')
    expect(card[d.i + 1]).toBe('')
    expect(card[d.i + 2]).not.toBe('')
  }
  expect((await ui.find({ type: 'Text', text: /^── Task agents/ }))?.text.startsWith('── Task agents · 2 running ')).toBe(true)
  // The last list row sits directly above the bottom border.
  expect(card.at(-2)).not.toBe('')
  await ui.unmount()
})

test('the sections: two blank rows before a heading and the tab card, one between a heading and its cards', async ($, on) => {
  const ui = await layoutPane($, on, [TWO_ROLES, FOLDED, { ...FOLDED, id: 'other/second', slug: 'second' }])
  for (const key of ['task:other/fix', 'task:other/second']) await ui.press({ key })
  const all = await drawnRows(ui)
  const at = (re: RegExp) => all.findIndex(r => re.test(r))
  const [session, repo] = [at(/^━━ THIS SESSION ━+$/), at(/^━━ ALSO IN THIS REPO ━+$/)]
  expect(all[0]).toMatch(/^\[this repo/)
  expect(session).toBe(3) // the scope button, two blank rows, the heading
  expect(blanksAfter(all, 0)).toBe(2)
  expect(all.slice(repo - 3, repo)).toEqual(['╰', '', ''])
  for (const h of [session, repo]) {
    expect(all[h]).toHaveLength(58)
    expect(blanksAfter(all, h)).toBe(1)
    expect(all[h + 2]).toBe('╭')
  }
  // A folded task is one bordered row, and cards are one blank row apart.
  const folded = all.slice(repo + 2, repo + 9)
  expect(folded.map(r => r.replace(/^(▸ \S+).*/, '$1'))).toEqual(['╭', '▸ fix', '╰', '', '╭', '▸ second', '╰'])
  // The last section, two blank rows, the tab card.
  const tabs = all.lastIndexOf('╭')
  expect(all.slice(tabs - 3, tabs)).toEqual(['╰', '', ''])
  expect(all[tabs + 1]).toMatch(/^History .*Ask .*More$/)
  await ui.unmount()
})

test('headings name what they hold, and only a non-empty section has one', async ($, on) => {
  const headings = async (ui: Awaited<ReturnType<typeof layoutPane>>) =>
    (await drawnRows(ui)).filter(r => r.startsWith('━━ ')).map(r => r.replace(/ ━+$/, '').slice(3))
  const mine = { ...PROGRAM, this_session: true }
  const ui = await layoutPane($, on, [mine, OTHER])
  expect(await headings(ui)).toEqual(['THIS SESSION']) // the other repo's task is out of this scope
  await ui.press({ key: 'scope' })
  expect(await headings(ui)).toEqual(['THIS SESSION', 'OTHER TASKS'])
  await ui.unmount()
})

test('with no session task the headings are THIS REPO, and ALL TASKS in the all-tasks scope', async ($, on) => {
  const ui = await layoutPane($, on, [PROGRAM, OTHER])
  const headings = async () => (await drawnRows(ui)).filter(r => r.startsWith('━━ ')).map(r => r.replace(/ ━+$/, '').slice(3))
  expect(await headings()).toEqual(['THIS REPO'])
  await ui.press({ key: 'scope' })
  expect(await headings()).toEqual(['ALL TASKS'])
  await ui.unmount()
})

test('a section with nothing to show has no divider', async ($, on) => {
  const bare = { ...OTHER, in_cwd: true, this_session: true }
  const ui = await layoutPane($, on, [bare])
  const all = await drawnRows(ui)
  expect(all.filter(r => r.startsWith('── '))).toEqual([])
  expect(all.filter(r => r.startsWith('╭'))).toHaveLength(2)
  await ui.unmount()
})

test('the More tab is sectioned: Index, Project agents, Session, Advanced options, orch-ui, Doctor, About, a blank row each side', async ($, on) => {
  const ui = await layoutPane($, on, [PROGRAM])
  await ui.press({ key: 'tab:more' })
  const all = await drawnRows(ui)
  const card = all.slice(all.lastIndexOf('╭'))
  const dividers = card.flatMap((r, i) => (r.startsWith('── ') ? [{ r, i }] : []))
  expect(dividers.map(d => d.r.replace(/ ─+$/, '').slice(3))).toEqual(['Index', 'Project agents', 'Session', 'Advanced options', 'orch-ui', 'Doctor', 'About'])
  for (const d of dividers) {
    expect(d.r).toHaveLength(56)
    expect(card[d.i - 1]).toBe('')
    expect(card[d.i - 2]).not.toBe('')
    expect(card[d.i + 1]).toBe('')
    expect(card[d.i + 2]).not.toBe('')
  }
  // Notes stay, one blank row between rows; the two About rows stay together.
  const opts = card.slice(dividers[3]!.i, dividers[4]!.i)
  expect(opts[2]).toMatch(/^\[x\] AI summaries/)
  expect(opts.slice(3, 6)).toEqual(['off shows the original text', '', expect.stringMatching(/^\[ \] Auto-answer/)])
  expect(card.slice(dividers[6]!.i + 2, -1).map(r => r.split(' ')[0])).toEqual(['orch', 'orch-index'])
  await ui.unmount()
})

test('the Index section is drawn only when it has rows', async ($, on) => {
  world(on)
  // Before the first fetch there is no index and no note, and no About.
  const ui = await $.ui.mount(PANE60('terminal'))
  await ui.press({ key: 'tab:more' })
  const all = await drawnRows(ui)
  expect(all.filter(r => r.startsWith('── ')).map(r => r.replace(/ ─+$/, '').slice(3))).toEqual(['Project agents', 'Session', 'Advanced options', 'orch-ui', 'Doctor'])
  await ui.unmount()
})

test('busyReason counts this session\'s task in another folder', () => {
  const spawn = { ts: 't', role: 'planner', agent: 'orch-planner', tier: 'opus/high', steps: null, milestone: null, returned: false }
  expect(busyReason([task({ in_cwd: false, this_session: true, running: { roles: [], last_spawn: spawn } })]))
    .toBe('planner was spawned and has not returned (task r/t)')
})

// -- the More tab's Project agents settings (M5 step 5) ----------------------------------------------------

test('More: the three Project agents rows show the settings; each press runs `setting set` with the next value (D14)', async ($, on) => {
  const { w, clock } = paWorld(on)
  await start($, clock)
  const ui = await $.ui.mount({ ...PANE, surface: 'desktop' })
  await ui.press({ key: 'tab:more' })
  expect(await buttonText(ui, 'pa-set:mode')).toBe('Open project agents: auto')
  expect(await buttonText(ui, 'pa-set:max')).toBe('Most open at once: 6')
  expect(await buttonText(ui, 'pa-set:idle')).toBe('Close after idle: 30 min')
  await ui.press({ key: 'pa-set:mode' })                       // auto -> offer
  expect(w.paRuns).toContainEqual(['setting', 'set', 'project_agents', 'offer'])
  expect(w.paFull).toContainEqual([ORCH, 'setting', 'set', 'project_agents', 'offer'])
  expect(await buttonText(ui, 'pa-set:mode')).toBe('Open project agents: offer')
  await ui.press({ key: 'pa-set:max' })                        // 6 -> 8
  expect(w.paRuns).toContainEqual(['setting', 'set', 'project_agents_max', '8'])
  expect(await buttonText(ui, 'pa-set:max')).toBe('Most open at once: 8')
  await ui.press({ key: 'pa-set:idle' })                       // 30 -> 60
  expect(w.paRuns).toContainEqual(['setting', 'set', 'project_agent_idle_min', '60'])
  expect(await buttonText(ui, 'pa-set:idle')).toBe('Close after idle: 60 min')
  await ui.unmount()
})

test('More: the ten Session rows show the settings; each press runs `setting set` with the next value', async ($, on) => {
  const { w, clock } = paWorld(on)
  await start($, clock)
  const ui = await $.ui.mount({ ...PANE, surface: 'desktop' })
  await ui.press({ key: 'tab:more' })
  expect(await buttonText(ui, 'fresh-set:resume')).toBe('Fresh start on resume: auto')
  expect(await buttonText(ui, 'fresh-set:checkpoint')).toBe('Fresh start at checkpoints: auto')
  expect(await buttonText(ui, 'fresh-set:adhoc')).toBe('Fresh-start button: on')
  expect(await buttonText(ui, 'fresh-set:threshold')).toBe('Big session from: 250K tokens')
  expect(await buttonText(ui, 'fresh-set:instructions')).toBe('orch instructions: inject')
  expect(await buttonText(ui, 'fresh-set:tracking')).toBe('Track all sessions: on')
  expect(await buttonText(ui, 'fresh-set:outline')).toBe('Outline big task files: on')
  expect(await buttonText(ui, 'fresh-set:grep')).toBe('Compact grep output: on')
  const sets = () => w.freshRuns.filter(a => a[2] === 'set')
  await ui.press({ key: 'fresh-set:resume' })                  // auto -> off
  expect(sets().at(-1)![0]).toBe(ORCH)                         // an argv array through the one orch path
  expect(sets().at(-1)!.slice(-3)).toEqual(['set', 'fresh_resume', 'off'])
  expect(await buttonText(ui, 'fresh-set:resume')).toBe('Fresh start on resume: off')
  await ui.press({ key: 'fresh-set:resume' })                  // off -> suggest
  expect(sets().at(-1)!.slice(-3)).toEqual(['set', 'fresh_resume', 'suggest'])
  await ui.press({ key: 'fresh-set:checkpoint' })              // auto -> off
  expect(sets().at(-1)!.slice(-3)).toEqual(['set', 'fresh_checkpoint', 'off'])
  await ui.press({ key: 'fresh-set:adhoc' })                   // on -> off
  expect(sets().at(-1)!.slice(-3)).toEqual(['set', 'fresh_adhoc', 'off'])
  await ui.press({ key: 'fresh-set:threshold' })               // 250 -> 400
  expect(sets().at(-1)!.slice(-3)).toEqual(['set', 'fresh_threshold_k', '400'])
  expect(await buttonText(ui, 'fresh-set:threshold')).toBe('Big session from: 400K tokens')
  await ui.press({ key: 'fresh-set:threshold' })               // 400 -> 150
  expect(sets().at(-1)!.slice(-3)).toEqual(['set', 'fresh_threshold_k', '150'])
  await ui.press({ key: 'fresh-set:instructions' })            // inject -> file
  expect(sets().at(-1)!.slice(-3)).toEqual(['set', 'instructions', 'file'])
  expect(await buttonText(ui, 'fresh-set:instructions')).toBe('orch instructions: file')
  await ui.press({ key: 'fresh-set:tracking' })                // on -> off
  expect(sets().at(-1)!.slice(-3)).toEqual(['set', 'session_tracking', 'off'])
  expect(await buttonText(ui, 'fresh-set:tracking')).toBe('Track all sessions: off')
  await ui.press({ key: 'fresh-set:outline' })                 // on -> off
  expect(sets().at(-1)!.slice(-3)).toEqual(['set', 'outline_reads', 'off'])
  expect(await buttonText(ui, 'fresh-set:outline')).toBe('Outline big task files: off')
  await ui.press({ key: 'fresh-set:grep' })                    // on -> off
  expect(sets().at(-1)!.slice(-3)).toEqual(['set', 'compact_grep', 'off'])
  expect(await buttonText(ui, 'fresh-set:grep')).toBe('Compact grep output: off')
  expect(await buttonText(ui, 'fresh-set:boundary')).toBe('Fresh start at task boundaries: auto')
  expect(await buttonText(ui, 'fresh-set:boundary-k')).toBe('Big at a boundary from: 100K tokens')
  await ui.press({ key: 'fresh-set:boundary' })                // auto -> off
  expect(sets().at(-1)!.slice(-3)).toEqual(['set', 'fresh_boundary', 'off'])
  await ui.press({ key: 'fresh-set:boundary-k' })              // 100 -> 150
  expect(sets().at(-1)!.slice(-3)).toEqual(['set', 'fresh_boundary_k', '150'])
  expect(await buttonText(ui, 'fresh-set:boundary-k')).toBe('Big at a boundary from: 150K tokens')
  expect(w.fresh).toEqual({
    fresh_resume: 'suggest', fresh_checkpoint: 'off', fresh_adhoc: 'off', fresh_threshold_k: '150', fresh_boundary: 'off', fresh_boundary_k: '150', instructions: 'file', session_tracking: 'off', outline_reads: 'off', compact_grep: 'off',
  })
  await ui.unmount()
})

test('More: an unreadable Session setting shows ? and takes no press; a refused press shows its line', async ($, on) => {
  const { w, clock } = paWorld(on)
  w.fresh.fresh_adhoc = 'maybe'
  await start($, clock)
  const ui = await $.ui.mount({ ...PANE, surface: 'desktop' })
  await ui.press({ key: 'tab:more' })
  expect(await buttonText(ui, 'fresh-set:adhoc')).toBe('Fresh-start button: ?')
  await ui.press({ key: 'fresh-set:adhoc' })
  expect(w.freshRuns.some(a => a[2] === 'set')).toBe(false)
  w.freshRefuses = true
  await ui.press({ key: 'fresh-set:resume' })
  expect(await paTexts(ui)).toContain('setting is not writable here')
  expect(await buttonText(ui, 'fresh-set:resume')).toBe('Fresh start on resume: auto')
  await ui.unmount()
})

test('More: a value outside the steps shows as it is, and the next press goes to the first step above it', async ($, on) => {
  const { w, clock } = paWorld(on)
  w.pa!.settings.project_agents_max = '7'
  w.pa!.settings.project_agent_idle_min = '45'
  await start($, clock)
  const ui = await $.ui.mount({ ...PANE, surface: 'desktop' })
  await ui.press({ key: 'tab:more' })
  expect(await buttonText(ui, 'pa-set:max')).toBe('Most open at once: 7')
  await ui.press({ key: 'pa-set:max' })                        // 7 -> 8
  expect(w.paRuns).toContainEqual(['setting', 'set', 'project_agents_max', '8'])
  await ui.press({ key: 'pa-set:idle' })                       // 45 -> 60
  expect(w.paRuns).toContainEqual(['setting', 'set', 'project_agent_idle_min', '60'])
  await ui.unmount()
})

test('More: a press that turns Project agents on draws the open card on the same refresh', async ($, on) => {
  const { w, clock } = paWorld(on)
  w.pa!.gate = paGate('off', 'setting')
  w.pa!.settings.project_agents = 'off'
  w.paOnSet = (name, value) => { if (name === 'project_agents') w.pa!.gate = paGate(value as 'auto') }
  await start($, clock)
  const ui = await $.ui.mount({ ...PANE, surface: 'desktop' })
  expect(await paButtonText(ui, 'pa:off')).toBe('▸ Project agents')
  await ui.press({ key: 'tab:more' })
  expect(await buttonText(ui, 'pa-set:mode')).toBe('Open project agents: off')
  expect(await paTexts(ui)).toContain('off: no tools and no messages; the card shows how to turn it on')
  await ui.press({ key: 'pa-set:mode' })                       // off -> auto
  expect(await ui.find({ type: 'Button', key: 'pa:off' })).toBeUndefined()
  expect(await paButtonText(ui, 'pa:card')).toMatch(/^[▾▸] Project agents/)
  expect(await buttonText(ui, 'pa-set:mode')).toBe('Open project agents: auto')
  await ui.unmount()
})

test('More: the note under Open project agents says no-terminal and carries the gate\'s detail', async ($, on) => {
  const { w, clock } = paWorld(on)
  w.pa!.gate = paGate('off', 'no-terminal')
  await start($, clock)
  const ui = await $.ui.mount({ ...PANE, surface: 'desktop' })
  await ui.press({ key: 'tab:more' })
  expect(await paTexts(ui)).toContain('on in settings, but this session is not in a supported terminal (Luneterm): LUNETERM_BIN is not set')
  expect(await paTexts(ui)).not.toContain('off: no tools and no messages')
  await ui.unmount()
})

test('More: an unreadable setting shows ? and takes no press', async ($, on) => {
  const { w, clock } = paWorld(on)
  w.pa!.settings.project_agents_max = 'many'
  await start($, clock)
  const ui = await $.ui.mount({ ...PANE, surface: 'desktop' })
  await ui.press({ key: 'tab:more' })
  expect(await buttonText(ui, 'pa-set:max')).toBe('Most open at once: ?')
  await ui.press({ key: 'pa-set:max' })
  expect(w.paRuns.some(a => a[1] === 'set')).toBe(false)
  await ui.unmount()
})

test('More: a refused `setting set` shows its first stderr line under the row, and the row keeps the stored value', async ($, on) => {
  const { w, clock } = paWorld(on)
  w.paSetRefuses = true
  await start($, clock)
  const ui = await $.ui.mount({ ...PANE, surface: 'desktop' })
  await ui.press({ key: 'tab:more' })
  await ui.press({ key: 'pa-set:mode' })
  expect(w.paRuns).toContainEqual(['setting', 'set', 'project_agents', 'offer'])
  expect(await paTexts(ui)).toContain('the setting file is read-only')
  expect(await buttonText(ui, 'pa-set:mode')).toBe('Open project agents: auto')
  await ui.unmount()
})

test('More: folding the tab runs no load; opening it does not wait for a setting read that never answers (F4)', async ($, on) => {
  const { w, clock } = paWorld(on)
  await start($, clock)
  const ui = await $.ui.mount({ ...PANE, surface: 'desktop' })
  await ui.press({ key: 'tab:more' })
  const runs = w.settingRuns.length
  const paRuns = w.paRuns.length
  await ui.press({ key: 'tab:more' })                          // folds
  expect(w.settingRuns.length).toBe(runs)
  expect(w.paRuns.length).toBe(paRuns)
  let release: () => void = () => {}
  w.paSettingHang = new Promise<void>(r => { release = r })   // the project_agent reads never answer
  await ui.press({ key: 'tab:more' })                          // opens: the tab draws without them
  expect(await buttonText(ui, 'pa-set:mode')).toBe('Open project agents: auto')
  expect(await buttonText(ui, 'opt-mythos')).toMatch(/^\[ \] Offer Mythos/)
  release()
  await ui.unmount()
})

// -- the prompt-cache record (session autopilot, step 3) ---------------------------------------------------------------

test('a main-loop turn end stores cache:<session id> = the prompt cache expiry; a re-write counts as the newest', async ($, on) => {
  const clock = mock.clock(on, { now: NOW })
  world(on)
  let expiresAt: number | undefined = NOW + 300000
  on('session.id', () => ({ value: 'sess-A' }))
  on('session.usage', () => ({ value: { context: { tokens: 1000 }, rateLimits: [], promptCache: expiresAt === undefined ? undefined : { isWarm: true, expiresAt } } as never }))
  const store = memStore(on, { 'cache:old': 1, other: 2 })
  await start($, clock)
  await endTurn($, clock)
  expect(store.get('cache:sess-A')).toBe(NOW + 300000)
  expect(store.get('other')).toBe(2)
  store.set('cache:later', 5)
  expiresAt = NOW + 600000
  await endTurn($, clock)
  expect(store.get('cache:sess-A')).toBe(NOW + 600000)
  expect([...store.keys()].filter(k => k.startsWith('cache:'))).toEqual(['cache:old', 'cache:later', 'cache:sess-A'])
  // a subagent's own turn end and a turn with nothing cached write nothing
  expiresAt = NOW + 900000
  await endTurn($, clock, { agentId: 'a1' })
  expect(store.get('cache:sess-A')).toBe(NOW + 600000)
  expiresAt = undefined
  await endTurn($, clock)
  expect(store.get('cache:sess-A')).toBe(NOW + 600000)
})

test('the cache record keeps the newest 200 sessions and no other key', async ($, on) => {
  const clock = mock.clock(on, { now: NOW })
  world(on)
  on('session.id', () => ({ value: 'sess-new' }))
  on('session.usage', () => ({ value: { context: { tokens: 1000 }, rateLimits: [], promptCache: { isWarm: true, expiresAt: NOW + 1 } } as never }))
  const seed: Record<string, unknown> = { other: 1 }
  for (let i = 0; i < 205; i++) seed[`cache:s${i}`] = i
  const store = memStore(on, seed)
  await start($, clock)
  await endTurn($, clock)
  const kept = [...store.keys()].filter(k => k.startsWith('cache:'))
  expect(kept).toHaveLength(200)
  expect(kept[0]).toBe('cache:s6')
  expect(kept.at(-1)).toBe('cache:sess-new')
  expect(store.get('other')).toBe(1)
})

test('a failing usage read leaves the record alone and the turn end unharmed', async ($, on) => {
  const clock = mock.clock(on, { now: NOW })
  world(on)
  on('session.id', () => ({ value: 'sess-A' }))
  on('session.usage', () => { throw new Error('no usage') })
  const store = memStore(on, { 'cache:sess-A': 7 })
  await start($, clock)
  await endTurn($, clock)
  expect(store.get('cache:sess-A')).toBe(7)
})

// -- fresh start (session autopilot, step 5) ---------------------------------------------------------------------

const FRESH_TASK = { ...IDLE_PROGRAM, this_session: true }
// A transcript whose last user/assistant row is `minutes` old, followed by the bookkeeping rows a resume appends just now.
const talk = (minutes: number) => [
  JSON.stringify({ type: 'user', timestamp: new Date(NOW - (minutes + 1) * 60000).toISOString(), message: { content: 'x'.repeat(300000) } }),
  JSON.stringify({ type: 'assistant', timestamp: new Date(NOW - minutes * 60000).toISOString() }),
  JSON.stringify({ type: 'system', timestamp: new Date(NOW).toISOString() }),
  '{"type":"last-prompt"', // cut
  JSON.stringify({ type: 'cost-state' }),
  JSON.stringify({ type: 'last-prompt' }),
  '',
].join('\n')
const FRESH_ROWS = [
  { role: 'user', text: 'first ask', toolUses: [] },
  { role: 'assistant', text: 'ok', toolUses: [] },
  { role: 'user', text: '', toolUses: [] },
  { role: 'user', text: 'second ask', toolUses: [] },
]
type FreshEnv = {
  id: string; tokens: number; surfaces: string[]; state: 'idle' | 'busy' | 'waiting'; transcript: string | null
  rows: object[]; loads: { role: string; text: string; toolUses: unknown[] }[][]; loadFails: string | null; skip: string | null
  warm?: boolean   // the engine's own `promptCache.isWarm`, when it reports one (D3 does not consult it)
}

// The pane with a session the fresh-start engine reads: its id, size, surfaces, state, transcript age, messages and `load`.
// Defaults: a 300K-token terminal session, idle, its transcript two hours old (cold), settings as the CLI's defaults.
// `marker`: the boundary marker `orch fresh status` reports from the start on.
async function freshPane($: Engine, on: On, tasks: object[], f: Partial<FreshEnv> & { settings?: Record<string, string>; marker?: Record<string, unknown>; files?: string[] } = {}, seed: Record<string, unknown> = {}) {
  const clock = mock.clock(on, { now: NOW })
  const w = world(on, { exitCode: 0, stdout: output(...tasks), stderr: '' })
  Object.assign(w.fresh, f.settings ?? {})
  if (f.marker !== undefined) w.freshDue = f.marker
  for (const file of f.files ?? []) w.files.add(file)
  const env: FreshEnv = {
    id: 'sess-A', tokens: 300000, surfaces: ['terminal'], state: 'idle', transcript: talk(2 * 60), rows: FRESH_ROWS, loads: [], loadFails: null, skip: null, ...f,
  }
  on('session.id', () => ({ value: env.id }))
  on('session.usage', () => ({ value: { context: { tokens: env.tokens }, rateLimits: [], ...(env.warm === undefined ? {} : { promptCache: { isWarm: env.warm } }) } as never }))
  on('session.surfaces', () => ({ value: env.surfaces as never }))
  on('session.info', () => ({ value: { transcriptPath: '/home/u/t.jsonl', state: { status: env.state } } as never }))
  on('session.state', (_, e) => ({ status: e.status }))
  // The transcript file: its text (null: unreadable), read by byte range as `$.fs.read` does.
  on('fs.stat', () => env.transcript === null
    ? { deny: 'ENOENT: no such file' }
    : { value: { kind: 'file' as const, size: new TextEncoder().encode(env.transcript).length, mtimeMs: NOW, isLink: false } })
  on('fs.read', (_, e) => {
    if (env.transcript === null) return { deny: 'ENOENT: no such file' }
    const from = e.offset ?? 0
    return { value: new TextDecoder().decode(new TextEncoder().encode(env.transcript).subarray(from, e.length === undefined ? undefined : from + e.length)) }
  })
  on('session.messages', () => ({ value: env.rows as never }))
  // The kit has no core beneath `session.load` and refuses an `{ id }` a test hook makes up, so a swap here always ends in a veto
  // (or a rejection): the tests see what was asked (the rows) and what a refusal does; the live probe covers a swap that binds.
  on('session.load', (_, e) => {
    env.loads.push([...(e.messages ?? [])] as never)
    if (env.loadFails) throw new Error(env.loadFails)
    return { skip: env.skip ?? 'test kit: no core' }
  })
  on('session.waitUntil', () => ({ value: undefined }))
  on('ui.log', (_, e) => { w.logs.push(JSON.stringify(e)); return { value: undefined } })
  const store = memStore(on, seed)
  await start($, clock)
  const ui = await $.ui.mount(PANE60('terminal'))
  return { clock, w, store, ui, env }
}
// Past the resumed start's delay.
const afterStart = async (clock: MockClock) => {
  await clock.advance(1600)
  await clock.settle()
}
const askFresh = async ($: Engine) => String((await $.tool.call({ tool: FRESH_TOOL_FULL })).result ?? '')

test('fresh: the seed is orch\'s note: how to go back and the task; a start with no task (the button, a resume) carries the user\'s last messages and names `orch resume --session`', () => {
  // Revision 2: a task's fresh start (resume, checkpoint) carries no messages, even when some are given.
  expect(seedText({ oldId: 'sess-A', tokens: 312400, reason: 'resume', task: 'app/build', last: ['one', 'two'] })).toBe([
    'orch started this conversation fresh to save tokens: the previous one (session sess-A, 312K tokens, cache expired) is kept; `/resume sess-A` returns to it.',
    'First run `orch resume app/build` and continue from its packet.',
  ].join('\n\n'))
  expect(seedText({ oldId: 's', tokens: 1000, reason: 'checkpoint', task: 't/x', last: ['one'] })).not.toContain('carried over')
  expect(seedText({ oldId: 'sess-A', tokens: 312400, reason: 'adhoc', task: null, last: ['one', 'two'] })).toBe([
    'orch started this conversation fresh to save tokens: the previous one (session sess-A, 312K tokens, left at your request) is kept; `/resume sess-A` returns to it.',
    'Run `orch resume --session sess-A` for where it stood (folder, changes, the last reply).',
    'Your last messages there, carried over by orch for context only: they were already handled in the previous conversation; do not act on them again unless the user asks.\n\n--- 1 of 2 ---\none\n\n--- 2 of 2 ---\ntwo',
  ].join('\n\n'))
  // Without a task or messages: the first sentence and the packet line. Other reasons say why the old one was left, never "cache expired".
  expect(seedText({ oldId: 's', tokens: 1000, reason: 'adhoc', task: null, last: [] })).toBe([
    'orch started this conversation fresh to save tokens: the previous one (session s, 1K tokens, left at your request) is kept; `/resume s` returns to it.',
    'Run `orch resume --session s` for where it stood (folder, changes, the last reply).',
  ].join('\n\n'))
  // A resume without a task is the same as the button: the packet line and the messages (D8).
  expect(seedText({ oldId: 's', tokens: 300000, reason: 'resume', task: null, last: ['one'] })).toBe([
    'orch started this conversation fresh to save tokens: the previous one (session s, 300K tokens, cache expired) is kept; `/resume s` returns to it.',
    'Run `orch resume --session s` for where it stood (folder, changes, the last reply).',
    'Your last messages there, carried over by orch for context only: they were already handled in the previous conversation; do not act on them again unless the user asks.\n\n--- 1 of 1 ---\none',
  ].join('\n\n'))
  expect(seedText({ oldId: 's', tokens: 1000, reason: 'checkpoint', task: 't/x', last: [] })).toContain('left at a checkpoint')
})

test('fresh: the last messages are the user\'s own texts, newest last, at most five, each cut to 2,000 characters', () => {
  const long = 'x'.repeat(5000)
  const rows = [
    ...[1, 2, 3, 4, 5, 6].map(n => ({ role: 'user', text: `m${n}` })),
    { role: 'assistant', text: 'an answer' },
    { role: 'user', text: '' },                                   // a tool result's row
    { role: 'user', text: '  ' },
    { role: 'user', text: 'orch-pane: the user answered parked questions.' },
    { role: 'user', text: 'The orch plugin sent a message:\norch-pane: the conversation was started fresh at your request.' },
    { role: 'user', text: 'orch started this conversation fresh to save tokens: …' },
    { role: 'user', text: long },
  ]
  const got = lastUserTexts(rows)
  expect(got.slice(0, 4)).toEqual(['m3', 'm4', 'm5', 'm6'])
  expect(got).toHaveLength(5)
  expect(got[4]).toHaveLength(2000)
  expect(got[4]!.endsWith('…')).toBe(true)
})

test('fresh: modes per entry point; the button is never automatic; an unread setting is off', () => {
  const s = { ...NO_FRESH, fresh_resume: 'auto', fresh_checkpoint: 'suggest', fresh_adhoc: 'on' }
  expect(freshMode('resume', s, false)).toBe('auto')
  expect(freshMode('checkpoint', s, false)).toBe('suggest')
  expect(freshMode('checkpoint', s, true)).toBe('auto')
  expect(freshMode('adhoc', s, false)).toBe('suggest')
  expect(freshMode('adhoc', s, true)).toBe('auto')
  expect(freshMode('adhoc', { ...s, fresh_adhoc: 'off' }, true)).toBe('off')
  expect(freshMode('resume', { ...s, fresh_resume: 'off' }, true)).toBe('off')
  expect(freshMode('resume', NO_FRESH, false)).toBe('off')
  expect(freshStepKey(FRESH_TASK as unknown as StatusTask)).toBe('fresh:app/build:2')
  expect(freshStepKey({ ...FRESH_TASK, state: 'planning', steps: { ...FRESH_TASK.steps, current: null, done: 0 } } as unknown as StatusTask)).toBe('fresh:app/build:planning-0')
})

test('fresh: a resumed big session with a cold cache swaps before the first prompt, once, with one seed row', async ($, on) => {
  const { env, store, w, clock } = await freshPane($, on, [FRESH_TASK], {}, { 'cache:sess-A': NOW - 1 })
  expect(env.loads).toHaveLength(0)  // not inside the start
  await afterStart(clock)
  expect(env.loads).toHaveLength(1)
  const [row] = env.loads[0]!
  expect(env.loads[0]).toHaveLength(1)
  expect(row!.role).toBe('user')
  expect(row!.toolUses).toEqual([])
  expect(row!.text.startsWith('orch started this conversation fresh to save tokens: the previous one (session sess-A, 300K tokens, cache expired)')).toBe(true)
  expect(row!.text).toContain('First run `orch resume app/build`')
  expect(row!.text.endsWith('First run `orch resume app/build` and continue from its packet.')).toBe(true)   // no carried messages (revision 2)
  expect(row!.text).not.toContain('second ask')
  // Vetoed here (see freshPane): a refusal writes no step key and wakes nobody; it is not tried again.
  expect(w.toasts.some(t => t.includes('Fresh start refused: test kit: no core'))).toBe(true)
  expect(store.get('fresh:app/build:2')).toBeUndefined()
  expect(w.wakes).toEqual([])
  await clock.advance(10000)
  expect(env.loads).toHaveLength(1)
})

// Each gate refuses on its own: the base case swaps; one change each keeps the conversation.
const RESUME_GATES: [string, Partial<FreshEnv> & { settings?: Record<string, string> }, object[], Record<string, unknown>, boolean][] = [
  ['the setting is off', { settings: { fresh_resume: 'off' } }, [FRESH_TASK], {}, false],
  ['the session is under the threshold', { tokens: 240000 }, [FRESH_TASK], {}, false],
  ['a lower threshold makes it big', { tokens: 240000, settings: { fresh_threshold_k: '150' } }, [FRESH_TASK], {}, true],
  ['the stored cache expiry is still ahead', {}, [FRESH_TASK], { 'cache:sess-A': NOW + 60000 }, false],
  ['the engine says warm but the stored expiry has passed (D3: the record decides)', { warm: true }, [FRESH_TASK], { 'cache:sess-A': NOW - 1 }, true],
  ['the engine says cold but the stored expiry is ahead (D3: the record decides)', { warm: false }, [FRESH_TASK], { 'cache:sess-A': NOW + 60000 }, false],
  ['no record and a last real row 10 minutes old (bookkeeping rows new)', { transcript: talk(10) }, [FRESH_TASK], {}, false],
  ['no record and a last real row two hours old (bookkeeping rows new)', {}, [FRESH_TASK], {}, true],
  ['no record and a two-hour-old real row behind 300K of bookkeeping (the tail read widens)', { transcript: `${talk(120)}${JSON.stringify({ type: 'cost-state', pad: 'y'.repeat(300000) })}\n` }, [FRESH_TASK], {}, true],
  ['no record and an unreadable transcript', { transcript: null }, [FRESH_TASK], {}, false],
  ['no record and no user or assistant row', { transcript: '{"type":"cost-state"}\n' }, [FRESH_TASK], {}, false],
  ['a subagent runs', {}, [{ ...PROGRAM, this_session: true }], {}, false],
  ['the session drives no task (D8: it starts fresh from its last messages)', {}, [IDLE_PROGRAM], {}, true],
  ['this step already started fresh', {}, [FRESH_TASK], { 'fresh:app/build:2': 'sess-0' }, false],
  ['the surface is not the terminal', { surfaces: ['desktop'] }, [FRESH_TASK], {}, false],
  ['the task waits at a gate', {}, [{ ...FRESH_TASK, state: 'awaiting_approval' }], {}, false],
  ['the person typed first', { state: 'busy' }, [FRESH_TASK], {}, false],
]
for (const [what, f, tasks, seed, swaps] of RESUME_GATES) {
  test(`fresh on resume: ${what} -> ${swaps ? 'swaps' : 'no swap'}`, async ($, on) => {
    const { env, clock } = await freshPane($, on, tasks, f, seed)
    await afterStart(clock)
    expect(env.loads).toHaveLength(swaps ? 1 : 0)
  })
}

test('fresh on resume, suggest: no swap; a toast and the button; a press swaps', async ($, on) => {
  const { env, clock, ui, w, store } = await freshPane($, on, [FRESH_TASK], { settings: { fresh_resume: 'suggest' } })
  await afterStart(clock)
  expect(env.loads).toHaveLength(0)
  expect(w.toasts.some(t => t.includes('Start fresh with my last messages'))).toBe(true)
  expect(await buttonText(ui, 'fresh-start')).toBe('Start fresh with my last messages')
  await ui.press({ key: 'fresh-start' })
  await clock.settle()
  expect(env.loads).toHaveLength(1)
  expect(store.get('fresh:app/build:2')).toBeUndefined()
})

test('fresh: at a gate the resume only offers the button', async ($, on) => {
  const gate = await freshPane($, on, [{ ...FRESH_TASK, state: 'awaiting_approval' }])
  await afterStart(gate.clock)
  expect(gate.env.loads).toHaveLength(0)
  expect(await buttonText(gate.ui, 'fresh-start')).toBe('Start fresh with my last messages')
})

test('fresh: outside the terminal a toast says how, and no button', async ($, on) => {
  const { env, clock, ui, w } = await freshPane($, on, [FRESH_TASK], { surfaces: ['desktop'] })
  await afterStart(clock)
  expect(env.loads).toHaveLength(0)
  expect(w.toasts.some(t => t.includes('needs the terminal') && t.includes('orch resume app/build'))).toBe(true)
  expect(await buttonText(ui, 'fresh-start')).toBeUndefined()
})

test('fresh_when_idle answers at once: off / not needed / busy / will start fresh', async ($, on) => {
  const { env, w } = await freshPane($, on, [FRESH_TASK], { tokens: 100000, settings: { fresh_resume: 'off' } })
  expect(await askFresh($)).toMatch(/^not needed: 100000 tokens \(big is 250K\)\..*compact_when_idle/)
  w.fresh.fresh_checkpoint = 'off'
  expect(await askFresh($)).toMatch(/^off\./)
  w.fresh.fresh_checkpoint = 'auto'
  env.tokens = 300000
  w.result = { exitCode: 0, stdout: output({ ...PROGRAM, this_session: true }), stderr: '' }
  expect(await askFresh($)).toBe('busy: a subagent is running (implementer; task app/build).')
  w.result = { exitCode: 0, stdout: output(FRESH_TASK), stderr: '' }
  expect(await askFresh($)).toMatch(/^will start fresh after this turn/)
  expect(env.loads).toHaveLength(0)
})

test('fresh at a checkpoint: the swap is tried when the turn ends, not during it, once per request', async ($, on) => {
  const { env, clock, w } = await freshPane($, on, [FRESH_TASK], { settings: { fresh_resume: 'off' } })
  await askFresh($)
  expect(env.loads).toHaveLength(0)
  await endTurn($, clock)
  expect(env.loads).toHaveLength(1)
  expect(env.loads[0]![0]!.text).toContain('left at a checkpoint')
  expect(env.loads[0]![0]!.text).not.toContain('carried over')
  expect(env.loads[0]![0]!.text).toContain('First run `orch resume app/build`')
  // Refused (the kit's veto): no wake; the next turn end does not try again unasked.
  expect(w.wakes).toEqual([])
  await endTurn($, clock)
  expect(env.loads).toHaveLength(1)
  expect(FRESH_WAKE_TEXT('app/build')).toContain('orch resume app/build')
})

test('fresh at a checkpoint: a refused fresh start leaves a compaction asked in the same turn to run', async ($, on) => {
  const { env, clock, w } = await freshPane($, on, [FRESH_TASK], { settings: { fresh_resume: 'off' } })
  await askFresh($)
  await $.tool.call({ tool: COMPACT_TOOL_FULL })
  await endTurn($, clock)
  expect(env.loads).toHaveLength(1)
  expect(w.compacts).toHaveLength(1)
})

test('fresh: the step key stops a second fresh start in the same step; the next step may', async ($, on) => {
  const { env, clock, w } = await freshPane($, on, [FRESH_TASK], { settings: { fresh_resume: 'off' } }, { 'fresh:app/build:2': 'sess-0' })
  expect(await askFresh($)).toMatch(/^not needed: already started fresh in this step/)
  await endTurn($, clock)
  expect(env.loads).toHaveLength(0)
  w.result = { exitCode: 0, stdout: output({ ...FRESH_TASK, steps: { ...FRESH_TASK.steps, current: ['3'] } }), stderr: '' }
  expect(await askFresh($)).toMatch(/^will start fresh after this turn/)
  await endTurn($, clock)
  expect(env.loads).toHaveLength(1)
})

test('fresh at a checkpoint, suggest: the tool says it will offer; the turn end shows the button and a toast, no swap', async ($, on) => {
  const { env, clock, ui, w } = await freshPane($, on, [FRESH_TASK], { settings: { fresh_resume: 'off', fresh_checkpoint: 'suggest' } })
  expect(await askFresh($)).toMatch(/^will offer the user a fresh start after this turn/)
  await endTurn($, clock)
  expect(env.loads).toHaveLength(0)
  expect(w.wakes).toEqual([])
  expect(await buttonText(ui, 'fresh-start')).toBe('Start fresh with my last messages')
  expect(w.toasts.some(t => t.includes('Start fresh with my last messages'))).toBe(true)
})

test('fresh: a rejected load is a toast with the reason and nothing else', async ($, on) => {
  const { env, clock, w, store } = await freshPane($, on, [FRESH_TASK], { settings: { fresh_resume: 'off' }, loadFails: 'under a turn' })
  await askFresh($)
  await endTurn($, clock)
  expect(env.loads).toHaveLength(1)
  expect(w.toasts.some(t => t.startsWith('{') && t.includes('Fresh start refused: '))).toBe(true)
  expect(store.get('fresh:app/build:2')).toBeUndefined()
  expect(w.wakes).toEqual([])
  // A veto from a hook is the same.
  env.loadFails = null
  env.skip = 'kept by a hook'
  await askFresh($)
  await endTurn($, clock)
  expect(w.toasts.some(t => t.includes('Fresh start refused: kept by a hook'))).toBe(true)
  expect(store.get('fresh:app/build:2')).toBeUndefined()
})

test('fresh, no task: a big session gets the button after a turn, never a swap by itself; a press swaps with no task line', async ($, on) => {
  const { env, clock, ui } = await freshPane($, on, [OTHER], { settings: { fresh_resume: 'off' } })   // (a resume would swap: D8)
  await afterStart(clock)
  await endTurn($, clock)
  await endTurn($, clock)
  expect(env.loads).toHaveLength(0)
  expect(await buttonText(ui, 'fresh-start')).toBe('Start fresh with my last messages')
  await ui.press({ key: 'fresh-start' })
  await clock.settle()
  expect(env.loads).toHaveLength(1)
  expect(env.loads[0]![0]!.text).toContain('left at your request')
  expect(env.loads[0]![0]!.text).not.toContain('First run `orch resume')
  expect(env.loads[0]![0]!.text).toContain('Run `orch resume --session sess-A` for where it stood')
  // the button's seed carries the user's own messages, newest last (the empty tool-result row is not one)
  expect(env.loads[0]![0]!.text.endsWith('do not act on them again unless the user asks.\n\n--- 1 of 2 ---\nfirst ask\n\n--- 2 of 2 ---\nsecond ask')).toBe(true)
})

test('fresh, no task: no button when the setting is off or the session is small', async ($, on) => {
  const { env, clock, ui, w } = await freshPane($, on, [OTHER], { settings: { fresh_adhoc: 'off' } })
  await endTurn($, clock)
  expect(await buttonText(ui, 'fresh-start')).toBeUndefined()
  w.fresh.fresh_adhoc = 'on'
  await ui.press({ key: 'tab:more' })           // a setting changed outside the pane is seen when the pane reloads them
  await clock.settle()
  env.tokens = 100000
  await endTurn($, clock)
  expect(await buttonText(ui, 'fresh-start')).toBeUndefined()
  env.tokens = 300000
  await endTurn($, clock)
  expect(await buttonText(ui, 'fresh-start')).toBe('Start fresh with my last messages')
  env.tokens = 10000
  await endTurn($, clock)
  expect(await buttonText(ui, 'fresh-start')).toBeUndefined()
})

test('fresh, turn end, with a task: the no-task hint asks orch nothing (no settings read, no status of its own)', async ($, on) => {
  // A big session that drives a task: no button, and no `setting get` or `status` process on later turn ends.
  const { w, clock, ui } = await freshPane($, on, [FRESH_TASK])
  await endTurn($, clock)
  const gets = w.freshRuns.length
  const statuses = w.runs.length
  await endTurn($, clock)
  await endTurn($, clock)
  expect(w.freshRuns.length).toBe(gets)
  expect(w.runs.length - statuses).toBe(2)   // the pane's own refresh at each turn end (one `status` each), none from the fresh-start hint
  expect(await buttonText(ui, 'fresh-start')).toBeUndefined()
})

test('fresh, turn end, no task: the settings are read once, then not again; the button stays', async ($, on) => {
  const { w, clock, ui } = await freshPane($, on, [OTHER])
  await endTurn($, clock)
  const read = w.freshRuns.length
  expect(read).toBeGreaterThan(0)
  await endTurn($, clock)
  await endTurn($, clock)
  expect(w.freshRuns.length).toBe(read)
  expect(await buttonText(ui, 'fresh-start')).toBe('Start fresh with my last messages')
})

test('fresh: a resume from the in-session picker (no session.start) is found when the state turns idle under a new id, grown big', async ($, on) => {
  const { env, clock } = await freshPane($, on, [FRESH_TASK], { tokens: 30000 }, { 'cache:sess-R': NOW - 1 })
  await afterStart(clock)
  expect(env.loads).toHaveLength(0)
  // The same conversation growing: no resume.
  env.tokens = 400000
  await $.session.state({ status: 'idle' })
  await afterStart(clock)
  expect(env.loads).toHaveLength(0)
  // A /clear: a new id, small.
  env.id = 'sess-C'
  env.tokens = 20000
  await $.session.state({ status: 'idle' })
  await afterStart(clock)
  expect(env.loads).toHaveLength(0)
  // The picker binds sess-R, big and cold: the resume path runs.
  env.id = 'sess-R'
  env.tokens = 300000
  await $.session.state({ status: 'busy' })
  await afterStart(clock)
  expect(env.loads).toHaveLength(0)
  await $.session.state({ status: 'idle' })
  await afterStart(clock)
  expect(env.loads).toHaveLength(1)
  expect(env.loads[0]![0]!.text).toContain('(session sess-R, 300K tokens, cache expired)')
})

// A conversation a fresh start replaced is the user's when they resume it: no swap, button or toast, here or in a new process
// (the ids are in `$.store`, which `seed` fills as an earlier process left it).
for (const mode of ['auto', 'suggest']) {
  test(`fresh on resume (${mode}) of a replaced conversation, cold and big: left as it is, and the debug log says why`, async ($, on) => {
    const { env, clock, ui, w } = await freshPane($, on, [FRESH_TASK], { settings: { fresh_resume: mode } }, { 'fresh-replaced': ['sess-0', 'sess-A'] })
    await afterStart(clock)
    expect(env.loads).toHaveLength(0)
    expect(await buttonText(ui, 'fresh-start')).toBeUndefined()
    expect(w.toasts).toEqual([])
    expect(w.logs.join('\n')).toContain('replaced sess-A before')
  })
}

test('fresh: the picker resumes a replaced conversation untouched; another one still swaps', async ($, on) => {
  const { env, clock, w } = await freshPane($, on, [FRESH_TASK], { tokens: 30000 }, { 'fresh-replaced': ['sess-R'], 'cache:sess-R': NOW - 1, 'cache:sess-S': NOW - 1 })
  await afterStart(clock)
  await $.session.state({ status: 'idle' })
  await clock.settle()
  env.id = 'sess-R'
  env.tokens = 300000
  await $.session.state({ status: 'idle' })
  await afterStart(clock)
  expect(env.loads).toHaveLength(0)
  expect(w.toasts).toEqual([])
  env.id = 'sess-S'
  env.tokens = 310000
  await $.session.state({ status: 'idle' })
  await afterStart(clock)
  expect(env.loads).toHaveLength(1)
  expect(env.loads[0]![0]!.text).toContain('(session sess-S,')
})

test('fresh: a replaced conversation still swaps when asked for at a checkpoint or by the button', async ($, on) => {
  const { env, clock } = await freshPane($, on, [FRESH_TASK], {}, { 'fresh-replaced': ['sess-A'] })
  await afterStart(clock)
  expect(env.loads).toHaveLength(0)
  await askFresh($)
  await endTurn($, clock)
  expect(env.loads).toHaveLength(1)
})

test('fresh, no task: the button after a turn works in a replaced conversation', async ($, on) => {
  const { env, clock, ui } = await freshPane($, on, [OTHER], {}, { 'fresh-replaced': ['sess-A'] })
  await afterStart(clock)
  await endTurn($, clock)
  expect(env.loads).toHaveLength(0)
  await ui.press({ key: 'fresh-start' })
  await clock.settle()
  expect(env.loads).toHaveLength(1)
})

test('fresh on resume: a stored list that cannot be read counts as not stored', async ($, on) => {
  const { env, clock } = await freshPane($, on, [FRESH_TASK], {}, { 'fresh-replaced': new Error('store: unreadable') })
  await afterStart(clock)
  expect(env.loads).toHaveLength(1)
})

// The kit's `session.load` never binds (see freshPane), so what a swap stores is checked on the list's own function.
test('fresh: the replaced ids are kept newest last, each once, at most 50', () => {
  const many = Array.from({ length: 50 }, (_, i) => `s${i}`)
  expect(withReplaced(undefined, 'a')).toEqual(['a'])
  expect(withReplaced(['a', 'b'], 'a')).toEqual(['b', 'a'])
  expect(withReplaced(many, 'new')).toEqual([...many.slice(1), 'new'])
  expect(withReplaced({ junk: true }, 'a')).toEqual(['a'])
  expect(replacedList(['a', 3, null, 'b'])).toEqual(['a', 'b'])
})

// -- Esc: what was asked for in a turn the user stopped ------------------------------------------------------

const STOPPED = { reason: 'aborted', isAborted: true }

test('Esc drops a requested fresh start, with one toast; no later turn end runs it', async ($, on) => {
  const { env, clock, w } = await freshPane($, on, [FRESH_TASK], { settings: { fresh_resume: 'off' } })
  await askFresh($)
  await endTurn($, clock, STOPPED)
  await endTurn($, clock)
  await endTurn($, clock)
  expect(env.loads).toHaveLength(0)
  expect(w.toasts).toEqual([expect.stringContaining('Turn stopped: the requested fresh start was cancelled.')])
})

test('Esc drops a requested compaction, with one toast; no later turn end runs it', async ($, on) => {
  const { w, clock } = await pane($, on, [IDLE_PROGRAM])
  await askCompact($)
  await endTurn($, clock, STOPPED)
  await endTurn($, clock)
  expect(w.compacts).toEqual([])
  expect(w.wakes).toEqual([])
  expect(w.toasts).toEqual([expect.stringContaining('Turn stopped: the requested compaction was cancelled.')])
})

test('Esc with nothing asked for says nothing; a subagent\'s stopped turn cancels nothing', async ($, on) => {
  const { w, clock } = await pane($, on, [IDLE_PROGRAM])
  await endTurn($, clock, STOPPED)
  expect(w.toasts).toEqual([])
  await askCompact($)
  await endTurn($, clock, { ...STOPPED, agentId: 'a1' })
  await endTurn($, clock)
  expect(w.compacts).toHaveLength(1)
  expect(w.toasts).toEqual([])
})

for (const reason of ['refusal', 'error']) {
  test(`a turn that ended in ${reason} still runs the requested compaction`, async ($, on) => {
    const { w, clock } = await pane($, on, [IDLE_PROGRAM])
    await askCompact($)
    await endTurn($, clock, { reason })
    expect(w.compacts).toHaveLength(1)
  })
}

test('Esc leaves a boundary marker for the next turn end', async ($, on) => {
  const { env, clock, w } = await boundaryPane($, on, [FRESH_TASK], due('approved'))
  await endTurn($, clock, STOPPED)
  expect(env.loads).toHaveLength(0)
  expect(doneOf(w)).toEqual([])
  await endTurn($, clock)
  expect(env.loads).toHaveLength(1)
})

test('fresh: a dialog open (state waiting) is not idle: the resume offers instead of swapping under it', async ($, on) => {
  const { env, clock, ui } = await freshPane($, on, [FRESH_TASK], { state: 'waiting' })
  await afterStart(clock)
  expect(env.loads).toHaveLength(0)
  expect(await buttonText(ui, 'fresh-start')).toBe('Start fresh with my last messages')
})

test('fresh: the last user/assistant row of a transcript piece; a cut first line, bookkeeping rows and junk are passed over', () => {
  const at = (iso: string) => Date.parse(iso)
  const rows = [
    '"type":"assistant","timestamp":"2026-10-29T10:29:00Z"}',   // the cut first line of a tail
    JSON.stringify({ type: 'user', timestamp: '2026-10-29T08:00:00Z' }),
    JSON.stringify({ type: 'assistant', timestamp: '2026-10-29T08:01:00Z' }),
    JSON.stringify({ type: 'system', timestamp: '2026-10-29T10:00:00Z' }),
    'not json',
    JSON.stringify({ type: 'assistant', timestamp: 'garbage' }),
    JSON.stringify({ type: 'last-prompt' }),
  ].join('\n')
  expect(lastTalkAt(rows, false)).toBe(at('2026-10-29T08:01:00Z'))
  expect(lastTalkAt(rows.split('\n').slice(1, 2).join('\n'), true)).toBe(at('2026-10-29T08:00:00Z'))
  expect(lastTalkAt('{"type":"assistant","timestamp":"2026-10-29T10:29:00Z"}', false)).toBeNull()
  expect(lastTalkAt('{"type":"assistant","timestamp":"2026-10-29T10:29:00Z"}', true)).toBe(at('2026-10-29T10:29:00Z'))
  expect(lastTalkAt('', true)).toBeNull()
})

// -- fresh start without a task (D8) -------------------------------------------------------------------------

test('fresh on resume, no task: a big cold session swaps with one seed row that names the packet and carries the last messages', async ($, on) => {
  const { env, clock } = await freshPane($, on, [OTHER])
  await afterStart(clock)
  expect(env.loads).toHaveLength(1)
  const text = env.loads[0]![0]!.text
  expect(text.startsWith('orch started this conversation fresh to save tokens: the previous one (session sess-A, 300K tokens, cache expired)')).toBe(true)
  expect(text).toContain('Run `orch resume --session sess-A` for where it stood (folder, changes, the last reply).')
  expect(text).not.toContain('First run `orch resume')
  expect(text.endsWith('--- 1 of 2 ---\nfirst ask\n\n--- 2 of 2 ---\nsecond ask')).toBe(true)
})

test('fresh on resume, no task: the setting off, a warm cache or a small session keep the conversation', async ($, on) => {
  const off = await freshPane($, on, [OTHER], { settings: { fresh_resume: 'off' } })
  await afterStart(off.clock)
  expect(off.env.loads).toHaveLength(0)
})

test('fresh on resume, no task, suggest: no swap; the button, and a press swaps with the messages', async ($, on) => {
  const { env, clock, ui } = await freshPane($, on, [OTHER], { settings: { fresh_resume: 'suggest' } })
  await afterStart(clock)
  expect(env.loads).toHaveLength(0)
  expect(await buttonText(ui, 'fresh-start')).toBe('Start fresh with my last messages')
  await ui.press({ key: 'fresh-start' })
  await clock.settle()
  expect(env.loads).toHaveLength(1)
  expect(env.loads[0]![0]!.text).toContain('Run `orch resume --session sess-A`')
  expect(env.loads[0]![0]!.text).toContain('second ask')
})

test('fresh, no task, outside the terminal: the toast names the packet of this session', async ($, on) => {
  const { env, clock, w } = await freshPane($, on, [OTHER], { surfaces: ['desktop'] })
  await afterStart(clock)
  expect(env.loads).toHaveLength(0)
  expect(w.toasts.some(t => t.includes('needs the terminal') && t.includes('orch resume --session sess-A'))).toBe(true)
})

test('fresh at a checkpoint still needs a task, and the no-task button still refuses a task session', async ($, on) => {
  const none = await freshPane($, on, [OTHER])
  expect(await askFresh($)).toMatch(/^off: this session drives no orch task\./)
  expect(none.env.loads).toHaveLength(0)
})

// -- fresh start at a task boundary (orch fresh) ---------------------------------------------------------------

// A marker carries the agent's decision (`orch fresh decide`); the default is a `clear`. `{ decision: undefined }` is an undecided one.
const decided = (action: string, over: Record<string, unknown> = {}) =>
  ({ action, reason: 'all of it is in the task files', saved: ['/t/app/build/plan.md'], keep: null, at: '2026-10-29T10:29:30Z', ...over })
const due = (boundary: string, over: Record<string, unknown> = {}) =>
  ({ key: `app/build:${boundary}`, task: 'app/build', boundary, milestone: null, at: '2026-10-29T10:29:00Z', told: false, decision: decided('clear'), ...over })
// The pane with a boundary marker due; a resume never swaps here (its own setting off).
async function boundaryPane($: Engine, on: On, tasks: object[], marker: Record<string, unknown> | null, f: Partial<FreshEnv> & { settings?: Record<string, string> } = {}) {
  const got = await freshPane($, on, tasks, { ...f, settings: { fresh_resume: 'off', ...(f.settings ?? {}) } })
  got.w.freshDue = marker
  return got
}
const freshCalls = (w: World, verb: string) => w.freshCli.filter(a => a[1] === verb)
const doneOf = (w: World) => freshCalls(w, 'done').map(a => a.slice(2))

test('boundary: the wake after a swap resumes the task, none after a task ended; the ended seed names retro.md, carries nothing', () => {
  expect(boundaryWake(due('approved') as FreshDue)).toBe(FRESH_WAKE_TEXT('app/build'))
  expect(boundaryWake(due('started') as FreshDue)).toBe(FRESH_WAKE_TEXT('app/build'))
  expect(boundaryWake(due('milestone-end', { milestone: 2 }) as FreshDue)).toBe(FRESH_WAKE_TEXT('app/build'))
  expect(boundaryWake(due('ended') as FreshDue)).toBeNull()
  const ended = seedText({ oldId: 's', tokens: 150000, reason: 'boundary', task: 'app/build', last: ['one'], ended: true })
  expect(ended).toBe([
    'orch started this conversation fresh to save tokens: the previous one (session s, 150K tokens, left at a task boundary) is kept; `/resume s` returns to it.',
    'The task app/build ended: nothing of it is left to do; its digest is in its retro.md, in the task\'s folder.',
  ].join('\n\n'))
  expect(parseFreshDue(JSON.stringify({ due: due('ended', { told: true }) }))).toEqual(due('ended', { told: true }) as FreshDue)
  expect(parseFreshDue('{"due": null}')).toBeNull()
  expect(parseFreshDue('{"due": {"key": "k", "task": "t", "boundary": "other"}}')).toBeUndefined()
  // A checkpoint is a boundary too; a marker with no decision (an old file, or the agent has not decided) has none; one that does
  // not parse has none, flagged.
  expect(parseFreshDue(JSON.stringify({ due: due('checkpoint') }))?.boundary).toBe('checkpoint')
  const bare = parseFreshDue(JSON.stringify({ due: due('approved', { decision: undefined }) }))!
  expect(bare.decision).toBeUndefined()
  expect(bare.badDecision).toBeUndefined()
  const cold = parseFreshDue(JSON.stringify({ due: due('approved', { decision: decided('compact', { keep: 'the open design talk', extra: 1 }) }) }))!
  expect(cold.decision).toEqual(decided('compact', { keep: 'the open design talk' }))
  for (const bad of ['x', 3, [], { action: 'bogus' }, { action: 'clear', saved: 'p' }, { action: 'compact', keep: 4 }]) {
    const got = parseFreshDue(JSON.stringify({ due: due('approved', { decision: bad }) }))!
    expect(got.decision).toBeUndefined()
    expect(got.badDecision).toBe(true)
  }
  expect(parseFreshDue('not json')).toBeUndefined()
  expect(freshThreshold({ ...NO_FRESH }, 'boundary')).toBe(100000)
  expect(freshThreshold({ ...NO_FRESH, fresh_boundary_k: 150, fresh_threshold_k: 400 }, 'boundary')).toBe(150000)
  expect(freshMode('boundary', { ...NO_FRESH, fresh_boundary: 'suggest' }, false)).toBe('suggest')
  expect(BOUNDARY_CARRY_ON(51400)).toBe('orch-pane: no fresh start was needed (51K tokens); carry on')
})

test('boundary: due, big and idle: the turn end swaps with the task\'s seed, no messages and no step key', async ($, on) => {
  const { env, clock, w, store } = await boundaryPane($, on, [FRESH_TASK], due('approved'))
  await endTurn($, clock)
  // The start's read (a clear-cold pending since an earlier run, step 3), then the turn end's.
  expect(freshCalls(w, 'status')).toEqual([['fresh', 'status', '--json', '--session', 'sess-A'], ['fresh', 'status', '--json', '--session', 'sess-A']])
  expect(env.loads).toHaveLength(1)
  const text = env.loads[0]![0]!.text
  expect(text).toContain('(session sess-A, 300K tokens, left at a task boundary)')
  expect(text.endsWith('First run `orch resume app/build` and continue from its packet.')).toBe(true)
  expect(text).not.toContain('second ask')
  expect(store.get('fresh:app/build:2')).toBeUndefined()
  // The kit refuses every load (see freshPane): a refused swap is not tried again; the agent, not told, gets no wake.
  expect(doneOf(w)).toEqual([['app/build:approved', '--outcome', 'offered', '--session', 'sess-A']])
  expect(w.wakes).toEqual([])
  await endTurn($, clock)
  expect(env.loads).toHaveLength(1)
})

test('boundary: a refused swap wakes an agent told to end its turn, once', async ($, on) => {
  const { env, clock, w } = await boundaryPane($, on, [FRESH_TASK], due('started', { told: true }))
  await endTurn($, clock)
  expect(env.loads).toHaveLength(1)
  expect(w.wakes).toEqual(['orch-pane: no fresh start now (the fresh start was refused); carry on'])
  await endTurn($, clock)
  expect(w.wakes).toHaveLength(1)
})

test('boundary: busy keeps the marker; the next idle turn end swaps', async ($, on) => {
  const { env, clock, w } = await boundaryPane($, on, [{ ...PROGRAM, this_session: true }], due('milestone-end', { milestone: 2 }))
  await endTurn($, clock)
  expect(env.loads).toHaveLength(0)
  expect(doneOf(w)).toEqual([])
  expect(w.freshDue).not.toBeNull()
  w.result = { exitCode: 0, stdout: output(FRESH_TASK), stderr: '' }
  await endTurn($, clock)
  expect(env.loads).toHaveLength(1)
  expect(env.loads[0]![0]!.text).toContain('left at a task boundary')
})

test('boundary: a small session clears the marker; a told agent is woken to carry on, an untold one is not', async ($, on) => {
  const { env, clock, w } = await boundaryPane($, on, [FRESH_TASK], due('approved', { told: true }), { tokens: 60000 })
  await endTurn($, clock)
  expect(env.loads).toHaveLength(0)
  expect(doneOf(w)).toEqual([['app/build:approved', '--outcome', 'skipped', '--session', 'sess-A']])
  expect(w.wakes).toEqual(['orch-pane: no fresh start was needed (60K tokens); carry on'])
  w.freshDue = due('started')
  await endTurn($, clock)
  expect(doneOf(w)).toHaveLength(2)
  expect(w.wakes).toHaveLength(1)
})

test('boundary: a task that ended swaps with the retro.md seed, no carried messages, and no wake', async ($, on) => {
  const { env, clock, w } = await boundaryPane($, on, [{ ...FRESH_TASK, state: 'done' }], due('ended'))
  await endTurn($, clock)
  expect(env.loads).toHaveLength(1)
  const text = env.loads[0]![0]!.text
  expect(text).toContain('The task app/build ended')
  expect(text).toContain('retro.md')
  expect(text).toContain('`/resume sess-A`')
  expect(text).not.toContain('orch resume')
  expect(text).not.toContain('second ask')
  expect(w.wakes).toEqual([])
})

test('boundary: a task waiting at a gate keeps the marker and offers nothing', async ($, on) => {
  const { env, clock, ui, w } = await boundaryPane($, on, [{ ...FRESH_TASK, state: 'awaiting_approval' }], due('started', { told: true }))
  await endTurn($, clock)
  expect(env.loads).toHaveLength(0)
  expect(doneOf(w)).toEqual([])
  expect(w.wakes).toEqual([])
  expect(await buttonText(ui, 'fresh-start')).toBeUndefined()
})

test('boundary, suggest: offers once, clears the marker, wakes a told agent', async ($, on) => {
  const { env, clock, ui, w } = await boundaryPane($, on, [FRESH_TASK], due('approved', { told: true }), { settings: { fresh_boundary: 'suggest' } })
  await endTurn($, clock)
  expect(env.loads).toHaveLength(0)
  expect(await buttonText(ui, 'fresh-start')).toBe('Start fresh with my last messages')
  expect(doneOf(w)).toEqual([['app/build:approved', '--outcome', 'offered', '--session', 'sess-A']])
  expect(w.wakes).toEqual(['orch-pane: no fresh start now (the setting is suggest; the user was offered one); carry on'])
  const toasts = w.toasts.length
  await endTurn($, clock)
  expect(w.toasts.length).toBe(toasts)
  expect(w.wakes).toHaveLength(1)
})

test('boundary: a compaction that ran this turn defers the marker to the next turn end', async ($, on) => {
  const { env, clock, w } = await boundaryPane($, on, [FRESH_TASK], due('approved'))
  await askCompact($)
  await endTurn($, clock)
  expect(w.compacts).toHaveLength(1)
  expect(freshCalls(w, 'status')).toHaveLength(1)     // the start's read only
  expect(env.loads).toHaveLength(0)
  await endTurn($, clock)
  expect(freshCalls(w, 'status')).toHaveLength(2)
  expect(env.loads).toHaveLength(1)
})

test('boundary: a session that never drove a task runs no `orch fresh`; a failing `orch fresh` does nothing', async ($, on) => {
  const none = await boundaryPane($, on, [OTHER], due('approved'))
  await endTurn($, none.clock)
  await endTurn($, none.clock)
  expect(none.w.freshCli).toEqual([])
  none.w.result = { exitCode: 0, stdout: output(FRESH_TASK), stderr: '' }
  none.w.freshCliFails = true
  await endTurn($, none.clock)                 // this turn's status read shows the task (D10), then `orch fresh` fails
  expect(freshCalls(none.w, 'status')).toHaveLength(1)
  expect(none.env.loads).toHaveLength(0)
  expect(none.w.wakes).toEqual([])
})

test('boundary, pane never placed (Q6): fresh_when_idle with a marker due says so and arms the turn end, which acts on it', async ($, on) => {
  const { env, clock, w } = await boundaryPane($, on, [OTHER], due('started', { told: true }))
  w.paneOpen = false
  await endTurn($, clock)
  expect(w.freshCli).toEqual([])                      // no task seen: the turn end asks orch nothing (D10)
  const answer = await askFresh($)
  expect(answer).toBe('a clear is decided (started): end the turn now and spawn nothing; orch-pane acts on it when the turn ends.')
  expect(env.loads).toHaveLength(0)
  await endTurn($, clock)
  expect(freshCalls(w, 'status')).toHaveLength(2)     // the tool's read, then the turn end's
  expect(env.loads).toHaveLength(1)
  expect(env.loads[0]![0]!.text).toContain('left at a task boundary')
  expect(env.loads[0]![0]!.text).toContain('First run `orch resume app/build`')
})

test('boundary: fresh_when_idle with nothing due answers as at a checkpoint and arms nothing', async ($, on) => {
  const { clock, w } = await boundaryPane($, on, [OTHER], null)
  w.paneOpen = false
  expect(await askFresh($)).toMatch(/^off: this session drives no orch task\./)
  await endTurn($, clock)
  expect(freshCalls(w, 'status')).toHaveLength(1)     // the tool's own read only
})

test('boundary: a big, idle session with an undecided marker is never swapped, however often the turn ends or told it is', async ($, on) => {
  const { env, clock, w } = await boundaryPane($, on, [FRESH_TASK], due('approved', { told: true, decision: undefined }))
  await endTurn($, clock)
  await endTurn($, clock)
  expect(freshCalls(w, 'status')).toHaveLength(3)     // the start's read and each turn end's
  expect(env.loads).toHaveLength(0)
  expect(w.compacts).toEqual([])
  expect(doneOf(w)).toEqual([])
  expect(w.wakes).toEqual([])
  expect(w.freshDue).not.toBeNull()
  expect(w.logs.some(l => l.includes('app/build:approved kept: no decision recorded'))).toBe(true)
})

test('boundary: a decision that does not parse reads as none: the marker stays, one debug line', async ($, on) => {
  const { env, clock, w } = await boundaryPane($, on, [FRESH_TASK], due('approved', { decision: { action: 'bogus' } }))
  await endTurn($, clock)
  expect(env.loads).toHaveLength(0)
  expect(doneOf(w)).toEqual([])
  expect(w.freshDue).not.toBeNull()
  expect(w.logs.filter(l => l.includes('the decision did not parse'))).toHaveLength(1)
})

test('boundary: clear-cold does nothing at the turn end and leaves the marker, a told agent included', async ($, on) => {
  const { env, clock, w } = await boundaryPane($, on, [FRESH_TASK], due('milestone-end', { milestone: 2, told: true, decision: decided('clear-cold') }))
  await endTurn($, clock)
  await endTurn($, clock)
  expect(env.loads).toHaveLength(0)
  expect(w.compacts).toEqual([])
  expect(doneOf(w)).toEqual([])
  expect(w.wakes).toEqual([])
  expect(w.freshDue).not.toBeNull()
})

test('boundary: compact runs one compaction with the agent\'s own words, marks it compacted and wakes with the compact text', async ($, on) => {
  const { env, clock, w } = await boundaryPane($, on, [FRESH_TASK], due('approved', { told: true, decision: decided('compact', { keep: 'the open design talk', saved: [] }) }))
  await endTurn($, clock)
  expect(w.compacts).toEqual(['the open design talk'])
  expect(env.loads).toHaveLength(0)
  expect(doneOf(w)).toEqual([['app/build:approved', '--outcome', 'compacted', '--session', 'sess-A']])
  expect(w.wakes).toEqual([COMPACT_WAKE_TEXT])
  await endTurn($, clock)
  expect(w.compacts).toHaveLength(1)
  expect(w.wakes).toHaveLength(1)
})

test('boundary: a compact at the end of a task wakes nobody', async ($, on) => {
  const { clock, w } = await boundaryPane($, on, [{ ...FRESH_TASK, state: 'done' }], due('ended', { decision: decided('compact', { keep: 'k', saved: [] }) }))
  await endTurn($, clock)
  expect(w.compacts).toEqual(['k'])
  expect(doneOf(w)).toEqual([['app/build:ended', '--outcome', 'compacted', '--session', 'sess-A']])
  expect(w.wakes).toEqual([])
})

test('boundary: a compact waits while an agent runs; one the engine refuses is marked skipped, a told agent woken, nothing retried', async ($, on) => {
  const busy = await boundaryPane($, on, [{ ...PROGRAM, this_session: true }], due('approved', { decision: decided('compact', { keep: 'k', saved: [] }) }))
  await endTurn($, busy.clock)
  expect(busy.w.compacts).toEqual([])
  expect(doneOf(busy.w)).toEqual([])
  expect(busy.w.freshDue).not.toBeNull()
})

test('boundary: a compaction the engine keeps refusing is skipped once and a told agent is woken', async ($, on) => {
  const { clock, w } = await boundaryPane($, on, [FRESH_TASK], due('started', { told: true, decision: decided('compact', { keep: 'k', saved: [] }) }))
  w.compactFails = 99
  await $.turn.complete(TURN)
  await clock.advance(10000)
  await clock.settle()
  expect(w.compacts).toEqual([])
  expect(doneOf(w)).toEqual([['app/build:started', '--outcome', 'skipped', '--session', 'sess-A']])
  expect(w.wakes).toHaveLength(1)
  expect(w.wakes[0]).toContain('the compaction was refused')
  expect(w.toasts.some(t => t.includes('Compaction skipped'))).toBe(true)
})

test('boundary: a clear decided at a checkpoint follows the checkpoint setting and seed, and wakes the task', async ($, on) => {
  const { env, clock, w } = await boundaryPane($, on, [FRESH_TASK], due('checkpoint', { told: true }), { settings: { fresh_checkpoint: 'suggest' } })
  await endTurn($, clock)
  expect(env.loads).toHaveLength(0)                    // suggest: an offer, not a swap
  expect(doneOf(w)).toEqual([['app/build:checkpoint', '--outcome', 'offered', '--session', 'sess-A']])
  expect(w.wakes).toEqual(['orch-pane: no fresh start now (the setting is suggest; the user was offered one); carry on'])
  w.freshDue = due('checkpoint', { key: 'app/build:checkpoint:2' })
  w.fresh.fresh_checkpoint = 'auto'
  await endTurn($, clock)
  expect(env.loads).toHaveLength(1)
  expect(env.loads[0]![0]!.text).toContain('left at a checkpoint')
  expect(env.loads[0]![0]!.text).toContain('First run `orch resume app/build`')
})

test('boundary: a clear at a checkpoint after a fresh start in the same step is skipped, and a told agent woken once', async ($, on) => {
  const { env, clock, w, store } = await boundaryPane($, on, [FRESH_TASK], due('checkpoint', { told: true }))
  store.set(freshStepKey(FRESH_TASK as unknown as StatusTask), 'sess-0')
  await endTurn($, clock)
  expect(env.loads).toHaveLength(0)
  expect(doneOf(w)).toEqual([['app/build:checkpoint', '--outcome', 'skipped', '--session', 'sess-A']])
  expect(w.wakes).toEqual([BOUNDARY_NOT_NOW('not needed: already started fresh in this step')])
  await endTurn($, clock)
  expect(w.wakes).toHaveLength(1)
})

test('boundary: a clear at a checkpoint in a busy session keeps the marker and wakes nobody', async ($, on) => {
  const { clock, w } = await boundaryPane($, on, [{ ...PROGRAM, this_session: true }], due('checkpoint', { told: true }))
  await endTurn($, clock)
  expect(doneOf(w)).toEqual([])
  expect(w.wakes).toEqual([])
  expect(w.freshDue).not.toBeNull()
})

test('boundary, suggest: a clear-cold becomes the offer at the turn end, closed as offered, no wake; the next prompt is not held', async ($, on) => {
  const { env, clock, ui, w } = await boundaryPane($, on, [FRESH_TASK], due('milestone-end', { milestone: 2, told: true, decision: decided('clear-cold') }), { settings: { fresh_boundary: 'suggest' } })
  await endTurn($, clock)
  expect(env.loads).toHaveLength(0)
  expect(await buttonText(ui, 'fresh-start')).toBe('Start fresh with my last messages')
  expect(doneOf(w)).toEqual([['app/build:milestone-end', '--outcome', 'offered', '--session', 'sess-A']])
  expect(w.wakes).toEqual([])
  const runs = w.freshCli.length
  expect(await typed($, 'go on')).toMatchObject({ text: 'go on' })
  await clock.settle()
  expect(w.freshCli.length).toBe(runs)
  expect(env.loads).toHaveLength(0)
})

test('boundary: a clear-cold whose fresh start the setting turned off is closed at the turn end, with no wake', async ($, on) => {
  const { clock, w } = await boundaryPane($, on, [FRESH_TASK], due('approved', { decision: decided('clear-cold') }), { settings: { fresh_boundary: 'off' } })
  await endTurn($, clock)
  expect(doneOf(w)).toEqual([['app/build:approved', '--outcome', 'skipped', '--session', 'sess-A']])
  expect(w.wakes).toEqual([])
})

test('boundary: a clear-cold that would be offered while the task waits at a gate is kept', async ($, on) => {
  const { clock, w } = await boundaryPane($, on, [{ ...FRESH_TASK, state: 'awaiting_approval' }], due('approved', { decision: decided('clear-cold') }), { surfaces: ['desktop'] })
  await endTurn($, clock)
  expect(doneOf(w)).toEqual([])
  expect(w.freshDue).not.toBeNull()
})

test('boundary: the fresh_when_idle tool says what to do with an undecided marker, and that clear-cold waits', async ($, on) => {
  const { env, clock, w } = await boundaryPane($, on, [OTHER], due('started', { decision: undefined }))
  w.paneOpen = false
  const answer = await askFresh($)
  expect(answer).toContain('a decision is due (started)')
  expect(answer).toContain('orch fresh decide')
  w.freshDue = due('started', { decision: decided('clear-cold') })
  const cold = await askFresh($)
  expect(cold).toContain('clear-cold is decided (started): orch-pane starts fresh on the user\'s next prompt once the prompt cache has expired.')
  expect(cold).toContain('record that with `orch fresh decide clear|compact|keep')         // a new decision replaces it (not silenced)
  expect(cold).toContain('else carry on.')
  w.freshDue = due('started', { decision: decided('compact', { keep: 'k', saved: [] }) })
  expect(await askFresh($)).toBe('a compact is decided (started): end the turn now and spawn nothing; orch-pane acts on it when the turn ends.')
  expect(env.loads).toHaveLength(0)
  await clock.settle()
})

// -- clear-cold on the user's next typed prompt (step 3) ----------------------------------------------------------

// A prompt the person typed at the terminal (Enter, the session idle), as the engine raises it.
const typed = ($: Engine, text: string, over: Record<string, unknown> = {}) =>
  $.prompt.submit({ text, origin: { kind: 'composer' }, wait: false, ...over } as never) as Promise<Record<string, unknown>>
const coldDue = (over: Record<string, unknown> = {}) => due('milestone-end', { milestone: 2, decision: decided('clear-cold'), ...over })
// A big, cold session whose clear-cold was decided before this run of the pane: the start's read sees it.
const coldPane = ($: Engine, on: On, f: Partial<FreshEnv> = {}) =>
  freshPane($, on, [FRESH_TASK], { ...f, marker: coldDue(), settings: { fresh_resume: 'off' } })
// The prompts with this text that reached the bottom.
const sentOf = (w: World, text: string) => w.submits.filter(s => s.text === text)
const iso = (ms: number) => new Date(ms).toISOString()

test('clear-cold: the pass-through cases (D8), the rows after a decision and the seed that quotes them (D5)', () => {
  const plain = { text: 'go on', origin: { kind: 'composer' } }
  expect(holdPassThrough(plain)).toBe(false)
  expect(holdPassThrough({ ...plain, text: 'mail me at a@b.c' })).toBe(false)
  for (const over of [
    { command: { name: 'review', args: '' } }, { isMeta: true }, { attachments: [{ type: 'image' }] }, { text: 'look at @src/a.ts' },
    { text: '@x first' }, { turnId: 't9' }, { origin: { kind: 'plugin' } }, { origin: { kind: 'bridge' } }, { origin: undefined },
  ]) expect(holdPassThrough({ ...plain, ...over } as never)).toBe(true)
  expect(holdPassThrough({ ...plain, attachments: [] })).toBe(false)

  const lines = [
    '{"type":"user","uuid":"cut',                                                    // a cut first line
    JSON.stringify({ type: 'user', uuid: 'u1', timestamp: iso(NOW - 4 * 3600000) }),
    JSON.stringify({ type: 'assistant', uuid: 'a1', timestamp: iso(NOW - 3.5 * 3600000) }),
    JSON.stringify({ type: 'system', uuid: 's1', timestamp: iso(NOW - 3.2 * 3600000) }),
    JSON.stringify({ type: 'user', uuid: 'u2', timestamp: iso(NOW - 2.5 * 3600000) }),
    'junk',
  ].join('\n')
  const times = rowTimes(lines, false)
  expect([...times.keys()]).toEqual(['u1', 'a1', 'u2'])
  const rows = [{ uuid: 'u0' }, { uuid: 'u1' }, { uuid: 'a1' }, { uuid: 'x' }, { uuid: 'u2' }, {}]
  expect(rowsAfter(rows, times, NOW - 3 * 3600000)).toEqual([{ uuid: 'x' }, { uuid: 'u2' }, {}])
  expect(rowsAfter(rows, times, NOW - 5 * 3600000)).toEqual([{ uuid: 'u1' }, { uuid: 'a1' }, { uuid: 'x' }, { uuid: 'u2' }, {}])
  expect(rowsAfter(rows, times, NOW)).toEqual([{}])
  expect(rowsAfter(rows, new Map(), NOW)).toEqual([])

  const seed = seedText({ oldId: 's', tokens: 150000, reason: 'boundary', task: 'app/build', last: ['ignored'], since: ['one', 'two'] })
  expect(seed).toBe([
    'orch started this conversation fresh to save tokens: the previous one (session s, 150K tokens, left at a task boundary) is kept; `/resume s` returns to it.',
    'First run `orch resume app/build` and continue from its packet.',
    'Your messages since orch decided to start this conversation fresh, carried over by orch for context only: they were already handled in the previous conversation; do not act on them again unless the user asks.\n\n--- 1 of 2 ---\none\n\n--- 2 of 2 ---\ntwo',
  ].join('\n\n'))
  expect(seedText({ oldId: 's', tokens: 150000, reason: 'boundary', task: 'app/build', last: [], since: [] }))
    .toBe(seedText({ oldId: 's', tokens: 150000, reason: 'boundary', task: 'app/build', last: [] }))
  expect(HOLD_TEXT('app/build')).toBe('orch is starting this session fresh (cache expired, decision of app/build); your prompt follows')
})

test('clear-cold: a typed prompt on a cold cache is held, the swap tried with the task seed, and the prompt submitted once as the user\'s own', async ($, on) => {
  const { env, clock, w } = await coldPane($, on)
  w.box = 'go on please'                                  // the engine puts a dropped prompt back in the box
  expect(await typed($, 'go on please')).toEqual({ drop: HOLD_TEXT('app/build') })
  await clock.settle()
  expect(env.loads).toHaveLength(1)
  const seed = env.loads[0]![0]!.text
  expect(seed).toContain('(session sess-A, 300K tokens, left at a task boundary)')
  expect(seed).toContain('First run `orch resume app/build`')
  // The kit refuses every load (see freshPane): the prompt goes back into this conversation, once, as the user's own; the box that
  // still held it is cleared; the refused decision is closed as a refused boundary swap is.
  const sent = sentOf(w, 'go on please')
  expect(sent).toHaveLength(1)
  expect(sent[0]!.origin).toMatchObject({ kind: 'plugin', asUser: true })
  expect(w.box).toBe('')
  expect(doneOf(w)).toEqual([['app/build:milestone-end', '--outcome', 'offered', '--session', 'sess-A']])
  expect(w.toasts.some(t => t.includes('no fresh start (the fresh start was refused); your prompt was sent to this conversation'))).toBe(true)
  // Closed: the next typed prompt goes straight on, with no `orch` run.
  const runs = [w.freshCli.length, w.runs.length, w.freshRuns.length]
  expect(await typed($, 'and again')).toMatchObject({ text: 'and again' })
  await clock.settle()
  expect([w.freshCli.length, w.runs.length, w.freshRuns.length]).toEqual(runs)
  expect(sentOf(w, 'and again')).toHaveLength(1)
})

test('clear-cold: a decision seen first at a turn end holds the next prompt; the seed quotes the user\'s messages since the decision (D5)', async ($, on) => {
  const at = NOW - 3 * 3600000
  const transcript = [
    { type: 'user', uuid: 'u1', timestamp: iso(NOW - 4 * 3600000) },
    { type: 'assistant', uuid: 'a1', timestamp: iso(at - 60000) },
    { type: 'user', uuid: 'u2', timestamp: iso(NOW - 2.5 * 3600000) },
    { type: 'assistant', uuid: 'a2', timestamp: iso(NOW - 2.4 * 3600000) },
    { type: 'user', uuid: 'u3', timestamp: iso(NOW - 2.3 * 3600000) },
    { type: 'user', uuid: 'u4', timestamp: iso(NOW - 2.2 * 3600000) },
    { type: 'assistant', uuid: 'a3', timestamp: iso(NOW - 2 * 3600000) },
  ].map(r => JSON.stringify(r)).join('\n') + '\n'
  const rows = [
    { uuid: 'u1', role: 'user', text: 'before the decision', toolUses: [] },
    { uuid: 'a1', role: 'assistant', text: 'decided', toolUses: [] },
    { uuid: 'u2', role: 'user', text: 'after one', toolUses: [] },
    { uuid: 'a2', role: 'assistant', text: 'ok', toolUses: [] },
    { uuid: 'u3', role: 'user', text: 'orch-pane: no fresh start now (x); carry on', toolUses: [] },
    { uuid: 'u4', role: 'user', text: 'after two', toolUses: [] },
    { uuid: 'a3', role: 'assistant', text: 'ok', toolUses: [] },
  ]
  const { env, clock, w } = await boundaryPane($, on, [FRESH_TASK], null, { transcript, rows })
  expect(await typed($, 'first')).toMatchObject({ text: 'first' })    // nothing decided yet
  w.freshDue = coldDue({ decision: decided('clear-cold', { at: iso(at) }) })
  await endTurn($, clock)
  expect(env.loads).toHaveLength(0)                                    // clear-cold does nothing at the turn end
  expect(await typed($, 'second')).toEqual({ drop: HOLD_TEXT('app/build') })
  await clock.settle()
  expect(env.loads).toHaveLength(1)
  const seed = env.loads[0]![0]!.text
  expect(seed).toContain('Your messages since orch decided to start this conversation fresh')
  expect(seed).toContain('--- 1 of 2 ---\nafter one\n\n--- 2 of 2 ---\nafter two')
  expect(seed).not.toContain('before the decision')
  expect(seed).not.toContain('orch-pane: no fresh start')
  expect(sentOf(w, 'second')).toHaveLength(1)
})

test('clear-cold: a warm cache or a small session lets the prompt through and keeps the decision', async ($, on) => {
  const warm = await coldPane($, on, { transcript: talk(10) })
  expect(await typed($, 'hello')).toMatchObject({ text: 'hello' })
  await warm.clock.settle()
  expect(warm.env.loads).toHaveLength(0)
  expect(doneOf(warm.w)).toEqual([])
  expect(warm.w.freshDue).not.toBeNull()
  expect(sentOf(warm.w, 'hello')).toHaveLength(1)
  expect(warm.w.submits.filter(s => (s.origin as { kind?: string } | undefined)?.kind === 'plugin')).toEqual([])
  // Small: below the boundary bar, nothing held either.
  warm.env.transcript = talk(2 * 60)
  warm.env.tokens = 60000
  expect(await typed($, 'small')).toMatchObject({ text: 'small' })
  await warm.clock.settle()
  expect(warm.env.loads).toHaveLength(0)
  expect(warm.w.freshDue).not.toBeNull()
})

test('clear-cold: with no clear-cold pending a typed prompt runs no `orch`', async ($, on) => {
  const { clock, w, env } = await boundaryPane($, on, [FRESH_TASK], due('approved'))
  const runs = [w.freshCli.length, w.runs.length, w.freshRuns.length]
  expect(await typed($, 'hi')).toMatchObject({ text: 'hi' })
  await clock.settle()
  expect([w.freshCli.length, w.runs.length, w.freshRuns.length]).toEqual(runs)
  expect(env.loads).toHaveLength(0)
})

test('clear-cold: each pass-through case (D8) goes straight on and holds nothing', async ($, on) => {
  const { clock, w, env } = await coldPane($, on)
  const cases: [string, Record<string, unknown>][] = [
    ['a slash command', { command: { name: 'review', args: 'x' } }],
    ['a meta prompt', { isMeta: true }],
    ['an image', { attachments: [{ type: 'image', id: 'i1' }] }],
    ['look at @src/a.ts', {}],
    ['typed over a turn', { turnId: 't1' }],
    ['from a peer', { origin: { kind: 'peer', from: 'x' } }],
  ]
  for (const [text, over] of cases) {
    const r = await typed($, text, over)
    expect(r.drop).toBeUndefined()
    expect(sentOf(w, text)).toHaveLength(1)
  }
  await clock.settle()
  expect(env.loads).toHaveLength(0)
  expect(w.freshDue).not.toBeNull()
  // A compaction running: the prompt goes on too.
  await askCompact($)
  w.compactFails = 99
  await $.turn.complete(TURN)
  await clock.settle()
  expect((await typed($, 'during a compaction')).drop).toBeUndefined()
  await clock.advance(10000)
  await clock.settle()
  expect(env.loads).toHaveLength(0)
})

test('clear-cold: a second prompt typed during a hold goes through; a session that never turns idle gets its held prompt back once', async ($, on) => {
  const { clock, w, env } = await coldPane($, on)
  env.state = 'busy'
  expect(await typed($, 'held')).toEqual({ drop: HOLD_TEXT('app/build') })
  await clock.settle()
  expect(await typed($, 'meanwhile')).toMatchObject({ text: 'meanwhile' })
  expect(sentOf(w, 'held')).toHaveLength(0)
  await clock.advance(6000)
  await clock.settle()
  expect(env.loads).toHaveLength(0)
  expect(sentOf(w, 'held')).toHaveLength(1)
  expect(sentOf(w, 'meanwhile')).toHaveLength(1)
  expect(doneOf(w)).toEqual([])
  expect(w.toasts.some(t => t.includes('no fresh start (the session did not turn idle); your prompt was sent to this conversation'))).toBe(true)
})

test('clear-cold: a decision gone by the re-read, or a load that throws, sends the prompt back once; a box holding other text is left alone', async ($, on) => {
  const { clock, w, env } = await coldPane($, on)
  w.freshDue = null                                        // closed since the start read it
  w.box = 'something else I typed'
  expect(await typed($, 'gone')).toEqual({ drop: HOLD_TEXT('app/build') })
  await clock.settle()
  expect(env.loads).toHaveLength(0)
  expect(sentOf(w, 'gone')).toHaveLength(1)
  expect(w.box).toBe('something else I typed')
  expect(w.fills).toEqual([])
  expect(w.toasts.some(t => t.includes('no fresh start (the decision is no longer recorded)'))).toBe(true)
  // Forgotten with the marker: the next prompt goes on with no `orch` run.
  const runs = w.freshCli.length
  expect(await typed($, 'next')).toMatchObject({ text: 'next' })
  expect(w.freshCli.length).toBe(runs)
})

test('clear-cold: a hook that fails before its answer lets the prompt through once', async ($, on) => {
  const { clock, w, env } = await coldPane($, on)
  Object.defineProperty(env, 'id', { get: () => { throw new Error('no session id') } })
  const r = await typed($, 'still goes')
  expect(r.drop).toBeUndefined()
  await clock.settle()
  expect(sentOf(w, 'still goes')).toHaveLength(1)
  expect(env.loads).toHaveLength(0)
})

test('clear-cold after a restart: a task that ended is in no status read, yet the marker file makes the start read it and hold the prompt', async ($, on) => {
  const file = freshDueFile({ home: '/home/u', sid: 'sess-A' })
  expect(file).toBe('/home/u/.claude/orch-data/sessions/fresh-due/sess-A.json')
  expect(freshDueFile({ home: '/h', dir: '/scratch/tasks', sid: 's' })).toBe('/scratch/tasks/.sessions/fresh-due/s.json')
  expect(freshDueFile({ home: '/h', data: 'C:\\data', dir: '/x', sid: 's' })).toBe('C:/data/sessions/fresh-due/s.json')
  const { clock, w, env } = await freshPane($, on, [OTHER], { marker: due('ended', { decision: decided('clear-cold') }), settings: { fresh_resume: 'off' }, files: [file] })
  await clock.settle()
  expect(freshCalls(w, 'status')).toHaveLength(1)
  expect(await typed($, 'after the restart')).toEqual({ drop: HOLD_TEXT('app/build') })
  await clock.settle()
  expect(env.loads).toHaveLength(1)
  expect(env.loads[0]![0]!.text).toContain('The task app/build ended')
  expect(sentOf(w, 'after the restart')).toHaveLength(1)
})

test('clear-cold: a load that throws is a refused swap: the prompt goes back once', async ($, on) => {
  const { clock, w, env } = await coldPane($, on, { loadFails: 'a turn is running' })
  expect(await typed($, 'boom')).toEqual({ drop: HOLD_TEXT('app/build') })
  await clock.settle()
  expect(env.loads).toHaveLength(1)
  expect(sentOf(w, 'boom')).toHaveLength(1)
  expect(w.toasts.some(t => t.includes('Fresh start refused'))).toBe(true)
  expect(doneOf(w)).toEqual([['app/build:milestone-end', '--outcome', 'offered', '--session', 'sess-A']])
})

// -- sessions that are not orch tasks (cards) ---------------------------------------------------------------

const SESSION_A = 'aaaaaaaa-0000-4000-8000-000000000001'
const SESSION_B = 'bbbbbbbb-0000-4000-8000-000000000002'
const SESSION_C = 'cccccccc-0000-4000-8000-000000000003'
const sess = (over: Partial<StatusSession> = {}): StatusSession => ({
  id: SESSION_B, title: 'Fix the parser', first_prompt: 'fix the parser', last_prompt: 'now the tests', cwd: '/proj', repo: '/proj',
  live: false, ended: 'clear', started: '2026-10-29T09:00:00Z', last_active: '2026-10-29T10:20:00Z', in_cwd: true, this_session: false, ...over,
})
const outputWith = (sessions: unknown, ...tasks: unknown[]) =>
  JSON.stringify({ schema: 1, generated: '2026-10-29T10:30Z', cwd: '/proj', tasks, ...(sessions === undefined ? {} : { sessions }) })

async function sessionPane($: Engine, on: On, sessions: unknown, tasks: object[] = [PROGRAM]) {
  on('session.id', () => ({ value: SESSION_ID }))
  const clock = mock.clock(on, { now: NOW })
  const w = world(on, { exitCode: 0, stdout: outputWith(sessions, ...tasks), stderr: '' })
  memStore(on)
  await start($, clock)
  const ui = await $.ui.mount(PANE60('terminal'))
  return { clock, w, ui }
}
const sessionKeys = async (ui: Ui) => (await buttons(ui)).filter(k => k.startsWith('session:'))

test('splitSessions: this session first, the rest by the folder unless all, five at most with the count', () => {
  const many = Array.from({ length: 8 }, (_, i) => sess({ id: `${i}`.repeat(8) + '-0000-4000-8000-000000000000' }))
  expect(SESSIONS_SHOWN).toBe(5)
  expect(splitSessions(undefined, false)).toEqual({ session: [], rest: [], more: 0 })
  expect(splitSessions('nope' as never, true)).toEqual({ session: [], rest: [], more: 0 })
  const a = sess({ id: SESSION_A, this_session: true, in_cwd: false })
  const b = sess({ id: SESSION_B })
  const c = sess({ id: SESSION_C, in_cwd: false })
  expect(splitSessions([c, b, a], false)).toEqual({ session: [a], rest: [b], more: 0 })
  expect(splitSessions([c, b, a], true)).toEqual({ session: [a], rest: [c, b], more: 0 })
  const got = splitSessions(many, false)
  expect(got.rest).toHaveLength(5)
  expect(got.more).toBe(3)
})

test('two sessions: this one under THIS SESSION, the other in the repo section, each a folded row with the badge', async ($, on) => {
  const { ui } = await sessionPane($, on, [sess({ id: SESSION_A, title: 'This talk', this_session: true, live: true, ended: null }), sess()])
  expect(await sessionKeys(ui)).toEqual([`session:${SESSION_A}`, `session:${SESSION_B}`])
  const all = await drawnRows(ui)
  const text = all.join('\n')
  expect(text.match(/not orchestrated/g)).toHaveLength(2)
  expect(text).toMatch(/This talk +not orchestrated · live/)
  expect(text).toMatch(/Fix the parser +not orchestrated · ended · 10m ago/)
  const at = (needle: string) => all.findIndex(r => r.includes(needle))
  expect(at('THIS SESSION')).toBeLessThan(at('This talk'))
  expect(at('This talk')).toBeLessThan(at('THIS REPO'))
  expect(at('THIS REPO')).toBeLessThan(at('Fix the parser'))
  // after the task cards of their own section
  expect(at('build')).toBeLessThan(at('Fix the parser'))
  // folded: no buttons and no prompts yet
  expect(text).not.toContain('now the tests')
  expect(await buttonText(ui, 'session:promote')).toBeUndefined()
  await ui.unmount()
})

test('a session outside this repo shows only with all tasks on', async ($, on) => {
  const { ui } = await sessionPane($, on, [sess({ id: SESSION_C, in_cwd: false, title: 'Far away' })], [])
  expect(await sessionKeys(ui)).toEqual([])
  expect(await allText(ui)).not.toContain('Far away')
  await ui.press({ key: 'scope' })
  expect(await sessionKeys(ui)).toEqual([`session:${SESSION_C}`])
  expect(await ui.find({ type: 'Text', text: /^━━ ALL TASKS ━+$/ })).toBeDefined()
  await ui.unmount()
})

test('a section with only sessions still has its heading', async ($, on) => {
  const { ui } = await sessionPane($, on, [sess()], [])
  expect(await ui.find({ type: 'Text', text: /^━━ THIS REPO ━+$/ })).toBeDefined()
  expect(await sessionKeys(ui)).toEqual([`session:${SESSION_B}`])
  await ui.unmount()
})

test('more than five in the repo: five cards and `· N more`', async ($, on) => {
  const list = Array.from({ length: 7 }, (_, i) => sess({ id: `${i + 1}`.repeat(8) + '-0000-4000-8000-000000000001', title: `Talk ${i + 1}` }))
  const { ui } = await sessionPane($, on, list, [])
  expect(await sessionKeys(ui)).toHaveLength(5)
  expect(await allText(ui)).toContain('· 2 more')
})

test('an older orch without `sessions`, or an empty list, draws exactly what it drew before', async ($, on) => {
  const { ui, w, clock } = await sessionPane($, on, undefined)
  const still = async () => (await drawnRows(ui)).map(r => r.replace(/[\u2800-\u28ff]/g, '*'))   // the spinner turns with the clock
  const before = await still()
  expect(before.join('\n')).not.toContain('not orchestrated')
  expect(await sessionKeys(ui)).toEqual([])
  w.result = { exitCode: 0, stdout: outputWith([], PROGRAM), stderr: '' }
  await clock.advance(8000)
  await clock.settle()
  expect(w.runs.filter(r => r.includes('status')).length).toBeGreaterThan(1)
  expect(await still()).toEqual(before)
  await ui.unmount()
})

test('an open session card shows its prompts and way back; another terminal\'s live one says so; Hide runs `orch sessions hide` and reads again', async ($, on) => {
  const { ui, w } = await sessionPane($, on, [sess(), sess({ id: SESSION_C, live: true, ended: null, title: 'Elsewhere' })])
  await ui.press({ key: `session:${SESSION_B}` })
  let text = await allText(ui)
  expect(text).toContain('“fix the parser”')
  expect(text).toContain('“now the tests”')
  expect(text).toContain(`/resume ${SESSION_B}`)
  expect(await buttonText(ui, 'session:promote')).toBeUndefined()      // only this session's own card has it
  await ui.press({ key: `session:${SESSION_C}` })
  text = await allText(ui)
  expect(text).toContain('live in another terminal')
  const statusRuns = w.runs.filter(r => r.includes('status')).length
  w.result = { exitCode: 0, stdout: outputWith([sess({ id: SESSION_C, live: true, ended: null, title: 'Elsewhere' })], PROGRAM), stderr: '' }
  await ui.press({ key: `session:hide:${SESSION_B}` })
  expect(w.sessionRuns).toEqual([[ORCH, 'sessions', 'hide', SESSION_B]])
  expect(w.runs.filter(r => r.includes('status')).length).toBeGreaterThan(statusRuns)
  expect(await sessionKeys(ui)).not.toContain(`session:${SESSION_B}`)
  await ui.unmount()
})

test('a refused Hide shows the first line of its stderr as a toast', async ($, on) => {
  const { ui, w } = await sessionPane($, on, [sess()])
  w.sessionHide = { exitCode: 1, stdout: '', stderr: 'orch: no session record matches \'bbbb\'\nmore\n' }
  await ui.press({ key: `session:${SESSION_B}` })
  await ui.press({ key: `session:hide:${SESSION_B}` })
  expect(w.toasts.some(t => t.includes("no session record matches 'bbbb'") && !t.includes('more'))).toBe(true)
})

test('Make it an orch task: only on this session\'s card, sends PROMOTE_TEXT once when idle, else a toast', async ($, on) => {
  let state = 'busy'
  on('session.info', () => ({ value: { transcriptPath: null, state: { status: state } } as never }))
  const { ui, w } = await sessionPane($, on, [sess({ id: SESSION_A, this_session: true, live: true, ended: null }), sess()])
  await ui.press({ key: `session:${SESSION_A}` })
  expect(await buttonText(ui, 'session:promote')).toBe('Make it an orch task')
  await ui.press({ key: 'session:promote' })
  expect(w.wakes).toEqual([])
  expect(w.toasts.some(t => t.includes('wait for the turn to end'))).toBe(true)
  state = 'idle'
  await ui.press({ key: 'session:promote' })
  expect(w.wakes).toEqual([PROMOTE_TEXT])
  expect(PROMOTE_TEXT.startsWith('orch-pane: ')).toBe(true)
  await ui.unmount()
})

test('lastUserTexts drops the promote prompt and the seed', () => {
  expect(lastUserTexts([
    { role: 'user', text: 'real one' }, { role: 'user', text: PROMOTE_TEXT }, { role: 'user', text: `The orch plugin sent a message:\n${PROMOTE_TEXT}` },
  ])).toEqual(['real one'])
})
