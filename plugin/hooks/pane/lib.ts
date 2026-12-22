// Pure logic of the pane: no `$`, no JSX. register.tsx draws with it; the tests call it directly.
import type {
  ChangeDraft, Draft, DoctorReport, FreshName, FreshReason, FreshSettings, IndexStatus, QState, ShowIf, StatusOption, StatusQuestion, StatusRole, StatusSession, StatusTask, Visibility,
} from '../../types'

export type { FreshName, FreshReason, FreshSettings }

// -- small text helpers ---------------------------------------------------------------------------

export const clip = (text: string, width: number) =>
  text.length <= width ? text : `${text.slice(0, Math.max(1, width - 1))}…`

const clamp = (n: number, lo: number, hi: number) => Math.max(lo, Math.min(hi, n))

// -- states ---------------------------------------------------------------------------------------

export const isRunning = (t: StatusTask) =>
  t.running.roles.length > 0 || (t.running.last_spawn !== null && !t.running.last_spawn.returned)

// The role's own spawn. `spawns` has one per running role; an orch older than that only has `last_spawn`.
export const spawnOf = (t: StatusTask, role: string | null) => {
  const { spawns, last_spawn: last } = t.running
  return spawns?.find(s => s.role === role) ?? (last && last.role === role ? last : null)
}

// Theme keys, so the colors follow the person's theme.
export function stateColor(state: string) {
  if (/done|merged|complete/.test(state)) return 'success'
  if (/block|fail|error|stop|abort/.test(state)) return 'error'
  if (/await|question|pause|wait/.test(state)) return 'warning'
  return 'claude'
}

// A state in which work is supposed to be moving (not finished, failed, or waiting on the person).
export const isActiveState = (state: string) => stateColor(state) === 'claude'

// -- time -----------------------------------------------------------------------------------------

export function elapsed(fromIso: string | null, now: number | null) {
  if (!fromIso || now === null) return null
  const from = Date.parse(fromIso)
  if (Number.isNaN(from)) return null
  const min = Math.max(0, Math.floor((now - from) / 60000))
  if (min < 60) return `${min}m`
  if (min < 48 * 60) return `${Math.floor(min / 60)}h ${min % 60}m`
  return `${Math.floor(min / 1440)}d`
}

export const ago = (fromIso: string | null, now: number | null) => {
  const e = elapsed(fromIso, now)
  return e === null ? null : `${e} ago`
}

// Local wall-clock HH:MM.
export const hhmm = (ms: number) => {
  const d = new Date(ms)
  return `${String(d.getHours()).padStart(2, '0')}:${String(d.getMinutes()).padStart(2, '0')}`
}

const LOG_RE = /^(\S+)\s+([\w-]+):\s+([\s\S]*)$/

export type Activity = { who: string; text: string; at: string | null }

// "2026-10-29T15:17Z implementer: started step(s) 6" → who, text, at.
export function lastActivity(t: StatusTask): Activity | null {
  const m = t.last_log ? LOG_RE.exec(t.last_log.trim()) : null
  if (m) {
    const [, at = '', who = '', rest = ''] = m
    let text = rest.trim()
    const again = `${who}:`
    while (text.startsWith(again)) text = text.slice(again.length).trim()
    return { who, text: text.replace(/\s+/g, ' '), at }
  }
  if (t.updated) return { who: '', text: 'updated', at: t.updated }
  return null
}

function parsed(iso: string | null | undefined) {
  if (!iso) return null
  const ms = Date.parse(iso)
  return Number.isNaN(ms) ? null : ms
}

// Minutes since the later of `updated` and the last log line; null when neither parses.
export function idleMinutes(t: StatusTask, now: number | null): number | null {
  if (now === null) return null
  const logAt = t.last_log ? parsed(LOG_RE.exec(t.last_log.trim())?.[1]) : null
  const times = [parsed(t.updated), logAt].filter((x): x is number => x !== null)
  if (times.length === 0) return null
  return Math.max(0, Math.floor((now - Math.max(...times)) / 60000))
}

export const STALE_MIN = 30

export const isStale = (t: StatusTask, now: number | null) =>
  isActiveState(t.state) && !isRunning(t) && (idleMinutes(t, now) ?? 0) > STALE_MIN

export const needsAttention = (t: StatusTask, now: number | null) =>
  (t.questions_open ?? 0) > 0 || !!t.error || isStale(t, now)

// Stable: tasks that need the person first, otherwise the input order.
export function sortByAttention(tasks: readonly StatusTask[], now: number | null): StatusTask[] {
  return tasks
    .map((t, i) => ({ t, i, a: needsAttention(t, now) ? 0 : 1 }))
    .sort((x, y) => x.a - y.a || x.i - y.i)
    .map(x => x.t)
}

// A task of this folder, or one this very session drives (`this_session`, set by `orch status --json --session`; absent on
// an older orch, then only the folder counts).
export const isMine = (t: StatusTask) => t.in_cwd === true || t.this_session === true

// Whether what is saved here is this session's to act on (wake, compact, auto-answer): it drives the task, or the task is
// of this folder and no live session drives it (`driver_live`; absent on an older orch, then the folder counts).
export const wakesHere = (t: StatusTask) => t.this_session === true || (t.in_cwd === true && t.driver_live !== true)

// The tasks to show: this session's first (most recently updated first), then the rest by attention. With `all` off the
// rest is this folder's tasks; a task of this session is never in both.
export function splitScope(tasks: readonly StatusTask[], all: boolean, now: number | null): { session: StatusTask[]; rest: StatusTask[] } {
  const lastAt = (t: StatusTask) => {
    const logAt = t.last_log ? parsed(LOG_RE.exec(t.last_log.trim())?.[1]) : null
    return Math.max(parsed(t.updated) ?? -Infinity, logAt ?? -Infinity)
  }
  const session = tasks
    .filter(t => t.this_session === true)
    .map((t, i) => ({ t, i, at: lastAt(t) }))
    .sort((x, y) => y.at - x.at || x.i - y.i)
    .map(x => x.t)
  const rest = sortByAttention(tasks.filter(t => t.this_session !== true && (all || t.in_cwd === true)), now)
  return { session, rest }
}

const baseName = (p: string) => p.replace(/[\\/]+$/, '').split(/[\\/]/).pop() ?? p

// Where a task lives: "myapp · [WT] orch-myapp-0006" (the worktree's folder), or just the repo name.
export function placeText(t: StatusTask): string {
  const repo = t.repo ?? (t.repo_path ? baseName(t.repo_path) : null)
  const wt = t.worktree ? `[WT] ${baseName(t.worktree)}` : null
  return [repo, wt].filter(Boolean).join(' · ')
}

export const scopeLabel = (all: boolean, elsewhere: number) =>
  all ? '[all tasks]' : elsewhere > 0 ? `[this repo · ${elsewhere} elsewhere]` : '[this repo]'

// -- code index -----------------------------------------------------------------------------------

export const STALE_ANSWER_WARN = 10

// Bytes as "660 KB", "1.4 GB".
export function bytesText(n: number): string {
  const units = ['B', 'KB', 'MB', 'GB', 'TB']
  let v = n
  let u = 0
  while (v >= 1024 && u < units.length - 1) {
    v /= 1024
    u++
  }
  return u === 0 ? `${Math.round(v)} B` : `${v >= 100 ? Math.round(v) : v.toFixed(1)} ${units[u]}`
}

export const secondsText = (s: number) => (s < 1 ? `${Math.round(s * 1000)} ms` : s < 60 ? `${s.toFixed(1)} s` : `${Math.floor(s / 60)}m ${Math.round(s % 60)}s`)

// The bundled orch-index target for this machine, the same table as the bin/orch-index launcher: Windows (where only
// x86_64 is bundled) by `windows`, elsewhere by `uname -sm` ("Darwin arm64"); '' when none fits.
export function indexTarget(windows: boolean, unameSm: string | null): string {
  if (windows) return 'x86_64-pc-windows-msvc'
  const [os, arch] = (unameSm ?? '').trim().split(/\s+/)
  if (os === 'Darwin' && (arch === 'arm64' || arch === 'aarch64')) return 'aarch64-apple-darwin'
  if (os === 'Darwin' && arch === 'x86_64') return 'x86_64-apple-darwin'
  if (os === 'Linux' && (arch === 'x86_64' || arch === 'amd64')) return 'x86_64-unknown-linux-musl'
  if (os === 'Linux' && (arch === 'aarch64' || arch === 'arm64')) return 'aarch64-unknown-linux-musl'
  return ''
}

// Where to look for orch-index, in the launcher's order: $ORCH_INDEX_REAL, the binary bundled in this plugin
// (bin/vendor/orch-index-<target>), ${ORCH_DATA:-<home>/.claude/orch-data}/bin/orch-index. `.exe` names on Windows;
// paths with forward slashes. The caller runs the first that exists, else the bare name (PATH).
export function indexCandidates(o: { root: string; home: string; windows: boolean; target: string; real?: string | null; data?: string | null }): string[] {
  const slash = (p: string) => p.replace(/\\/g, '/')
  const exe = o.windows ? '.exe' : ''
  const data = o.data ? slash(o.data) : `${slash(o.home)}/.claude/orch-data`
  return [
    ...(o.real ? [slash(o.real)] : []),
    ...(o.target ? [`${slash(o.root)}/bin/vendor/orch-index-${o.target}${exe}`] : []),
    `${data}/bin/orch-index${exe}`,
  ]
}

// `orch-index status --json` output → IndexStatus, or null when it is not schema 1.
export function parseIndex(text: string): IndexStatus | null {
  try {
    const v = JSON.parse(text) as Partial<IndexStatus> | null
    const states = ['none', 'current', 'stale', 'outdated']
    return v && v.schema === 1 && typeof v.state === 'string' && states.includes(v.state) ? (v as IndexStatus) : null
  } catch {
    return null
  }
}

// `orch doctor --json` output -> the report, or null unless it is schema 1 with a checks array.
export function parseDoctor(text: string): DoctorReport | null {
  try {
    const v = JSON.parse(text) as Partial<DoctorReport> | null
    return v && v.schema === 1 && Array.isArray(v.checks) ? (v as DoctorReport) : null
  } catch {
    return null
  }
}

// The one line shown when the run gave no report: the first stderr line, else the exit code.
export function doctorCouldNot(exitCode: number, stderr: string): string {
  const first = stderr.split('\n').map(l => l.trim()).find(l => l.length > 0)
  return `orch doctor could not run: ${first ?? `exit ${exitCode}`}`
}

export const doctorProblems = (r: DoctorReport) => r.checks.filter(c => c.status !== 'ok')
export const doctorAutoCount = (r: DoctorReport) => doctorProblems(r).filter(c => c.fix?.kind === 'auto').length
// Fixes that did not happen: shown after a `--fix` run, one line each.
export const doctorUnfixed = (r: DoctorReport) => (r.fixed ?? []).filter(f => f.result !== 'done')

// Theme key and words for the index state: latest / stale / outdated / not built.
export function indexLook(ix: IndexStatus): { color: string; words: string } {
  if (ix.indexing) return { color: 'claude', words: 'indexing…' }
  switch (ix.state) {
    case 'current':
      return { color: 'success', words: 'latest' }
    case 'stale':
      return { color: 'warning', words: ix.commits_behind ? `stale · ${ix.commits_behind} behind` : 'stale' }
    case 'outdated':
      return { color: 'warning', words: 'outdated' }
    default:
      return { color: 'error', words: 'not built' }
  }
}

export const indexNeedsAnswerWarning = (ix: IndexStatus) => (ix.usage?.stale_answer_pct ?? 0) > STALE_ANSWER_WARN

// The collapsed row's facts: size and how long ago it was revised.
export function indexHeadline(ix: IndexStatus, now: number | null): string {
  const parts = [ix.db_bytes === null ? null : bytesText(ix.db_bytes), ix.indexed_at ? `revised ${ago(ix.indexed_at, now) ?? ix.indexed_at}` : null]
  return parts.filter(Boolean).join(' · ')
}

const SPARK = '▁▂▃▄▅▆▇█'

// One block per run, oldest first, scaled to the slowest.
export function sparkline(values: readonly number[]): string {
  const max = Math.max(...values)
  if (values.length === 0 || !(max > 0)) return SPARK[0]!.repeat(values.length)
  return values.map(v => SPARK[clamp(Math.round((v / max) * (SPARK.length - 1)), 0, SPARK.length - 1)]).join('')
}

const count = (n: number) => n.toLocaleString('en-US')

const pct = (n: number) => `${Number.isInteger(n) ? n : n.toFixed(1)}%`

export type DetailRow = { label: string; text: string; warn?: true }

// The expanded section's rows; each omitted when the index does not report it.
export function indexDetails(ix: IndexStatus, now: number | null): DetailRow[] {
  const rows: DetailRow[] = []
  const short = (sha: string | null) => (sha ? sha.slice(0, 10) : null)
  if (ix.state === 'none') {
    rows.push({ label: 'index', text: 'not built', warn: true }, { label: 'fix', text: 'run `orch-index index`' })
    return rows
  }
  if (ix.indexed_commit) {
    const behind = ix.state === 'stale' ? (ix.commits_behind ? ` · ${ix.commits_behind} commit${ix.commits_behind === 1 ? '' : 's'} behind HEAD ${short(ix.head_commit)}` : ` · HEAD is ${short(ix.head_commit)}`) : ''
    rows.push({ label: 'commit', text: `${short(ix.indexed_commit)}${behind}` })
  }
  if (ix.state === 'outdated') {
    rows.push({ label: 'extractor', text: `built by v${ix.extractor_version ?? '?'}, this orch-index is v${ix.binary_extractor_version ?? '?'}`, warn: true })
  }
  if (ix.indexed_at) rows.push({ label: 'revised', text: `${ago(ix.indexed_at, now) ?? ix.indexed_at} · ${ix.indexed_at}` })
  if (ix.counts) {
    const c = ix.counts
    rows.push({ label: 'contents', text: `${count(c.files)} files · ${count(c.symbols)} symbols · ${count(c.refs)} refs · ${count(c.includes)} includes` })
  }
  const langs = Object.entries(ix.languages ?? {}).sort((a, b) => b[1] - a[1])
  if (langs.length) rows.push({ label: 'languages', text: langs.map(([k, n]) => `${k} ${count(n)}`).join(' · ') })
  if (ix.parse_error_files) {
    rows.push({ label: 'parse errors', text: `${count(ix.parse_error_files)} files, ${count(ix.parse_error_structural ?? 0)} at declaration level`, warn: true })
  }
  const last = ix.last_index
  if (last) {
    const rate = last.files_per_sec ? ` · ${Math.round(last.files_per_sec)} files/s` : ''
    rows.push({ label: 'last run', text: `${last.kind} · ${secondsText(last.seconds)} · ${count(last.extracted)} extracted${last.reused !== undefined ? `, ${count(last.reused)} reused` : ''}${rate}` })
  }
  if (ix.history && ix.history.length > 1) {
    const runs = [...ix.history].reverse()
    rows.push({ label: 'run time', text: `${sparkline(runs.map(h => h.seconds))}  last ${runs.length} runs, slowest ${secondsText(Math.max(...runs.map(h => h.seconds)))}` })
  }
  const u = ix.usage
  if (u && u.queries > 0) {
    rows.push({ label: 'queries', text: `${count(u.queries)} in ${u.window_days}d${u.last_query_at ? ` · last ${ago(u.last_query_at, now) ?? u.last_query_at}` : ''}` })
    for (const [name, v] of Object.entries(u.by_command ?? {}).sort((a, b) => b[1].n - a[1].n)) {
      rows.push({ label: `  ${name}`, text: `${count(v.n)} · p50 ${v.p50_ms} ms · p95 ${v.p95_ms} ms` })
    }
    rows.push({ label: 'answers', text: `${pct(u.zero_hit_pct)} empty · ${pct(u.stale_answer_pct)} from a stale index`, ...(indexNeedsAnswerWarning(ix) ? { warn: true as const } : {}) })
    const mix = Object.entries(u.label_mix ?? {}).filter(([, f]) => f > 0).sort((a, b) => b[1] - a[1])
    if (mix.length) rows.push({ label: 'trust', text: mix.map(([k, f]) => `${k.replace('_', '-')} ${pct(Math.round(f * 100))}`).join(' · ') })
  }
  if (ix.state !== 'current') rows.push({ label: 'fix', text: 'run `orch-index index`' })
  return rows
}

// -- markdown-lite --------------------------------------------------------------------------------

export type MdRun = { text: string; code?: true; bold?: true; key?: true }
export type MdLine = { lead: string; runs: MdRun[] }

type Style = Omit<MdRun, 'text'>
type Word = MdRun[]

const sameStyle = (a: Style, b: Style) => !!a.code === !!b.code && !!a.bold === !!b.bold && !!a.key === !!b.key

function styleOf(r: MdRun): Style {
  const s: Style = {}
  if (r.code) s.code = true
  if (r.bold) s.bold = true
  if (r.key) s.key = true
  return s
}

// Inline marks: `code` and **bold**; an unclosed mark stays literal.
function inline(text: string): MdRun[] {
  const runs: MdRun[] = []
  const re = /`([^`]+)`|\*\*([^*]+?)\*\*/g
  let last = 0
  for (let m = re.exec(text); m; m = re.exec(text)) {
    if (m.index > last) runs.push({ text: text.slice(last, m.index) })
    if (m[1] !== undefined) runs.push({ text: m[1], code: true })
    else runs.push({ text: m[2] ?? '', bold: true })
    last = m.index + m[0].length
  }
  if (last < text.length) runs.push({ text: text.slice(last) })
  return runs
}

// A bullet's leading `key:` or `**key:**` becomes a key run.
function keyed(content: string): MdRun[] {
  const bold = /^\*\*([^*\s][^*]{0,23}):\*\*\s*([\s\S]*)$/.exec(content)
  if (bold) return [{ text: `${bold[1]}:`, key: true }, ...(bold[2] ? [{ text: ' ' }, ...inline(bold[2])] : [])]
  const plain = /^([^\s:`*][^:`*]{0,23}):(?:\s+([\s\S]*))?$/.exec(content)
  if (plain && (plain[1] ?? '').split(' ').length <= 3) {
    return [{ text: `${plain[1]}:`, key: true }, ...(plain[2] ? [{ text: ' ' }, ...inline(plain[2])] : [])]
  }
  return inline(content)
}

// Runs → words (no whitespace inside a word; a word may mix styles, as `foo`s).
function words(runs: MdRun[]): Word[] {
  const out: Word[] = []
  let cur: Word = []
  for (const r of runs) {
    for (const piece of r.text.split(/(\s+)/)) {
      if (piece === '') continue
      if (/^\s+$/.test(piece)) {
        if (cur.length) out.push(cur)
        cur = []
        continue
      }
      cur.push({ ...styleOf(r), text: piece })
    }
  }
  if (cur.length) out.push(cur)
  return out
}

const wordLen = (w: Word) => w.reduce((n, r) => n + r.text.length, 0)

function pushRun(runs: MdRun[], r: MdRun) {
  const prev = runs[runs.length - 1]
  if (prev && sameStyle(prev, r)) prev.text += r.text
  else runs.push({ ...r })
}

// Cut a word into pieces of at most `room` characters, keeping styles.
function hardBreak(w: Word, room: number): Word[] {
  const pieces: Word[] = []
  let cur: Word = []
  let len = 0
  for (const r of w) {
    let text = r.text
    while (text.length > 0) {
      const take = Math.min(room - len, text.length)
      cur.push({ ...styleOf(r), text: text.slice(0, take) })
      len += take
      text = text.slice(take)
      if (len === room) {
        pieces.push(cur)
        cur = []
        len = 0
      }
    }
  }
  if (cur.length) pieces.push(cur)
  return pieces
}

function wrapRuns(runs: MdRun[], lead: string, cont: string, width: number): MdLine[] {
  const lines: MdLine[] = []
  let line: MdLine = { lead, runs: [] }
  let len = 0
  const room = () => Math.max(1, width - line.lead.length)
  const flush = () => {
    lines.push(line)
    line = { lead: cont, runs: [] }
    len = 0
  }
  for (const w of words(runs)) {
    const wl = wordLen(w)
    if (len > 0 && len + 1 + wl > room()) flush()
    if (wl > room() - (len > 0 ? len + 1 : 0)) {
      // Longer than a whole line: start it on its own line and cut it.
      if (len > 0) flush()
      const parts = hardBreak(w, room())
      parts.forEach((p, i) => {
        if (i > 0) flush()
        for (const r of p) pushRun(line.runs, r)
        len = wordLen(p)
      })
      continue
    }
    if (len > 0) {
      // The space takes the style shared by both neighbours (a space inside `a b`), else none.
      const prev = line.runs[line.runs.length - 1]
      const next = w[0]
      pushRun(line.runs, prev && next && sameStyle(prev, next) ? { ...styleOf(next), text: ' ' } : { text: ' ' })
      len += 1
    }
    for (const r of w) pushRun(line.runs, r)
    len += wl
  }
  if (line.runs.length > 0 || lines.length === 0) lines.push(line)
  return lines
}

type Block = { indent: number; marker: string | null; content: string }

const BULLET_RE = /^([-*]|\d+[.)])\s+([\s\S]*)$/

// Source lines → logical blocks; an indented plain line that continues a bullet's text joins it.
function blocks(text: string): (Block | null)[] {
  const out: (Block | null)[] = []
  for (const raw of text.replace(/\t/g, '  ').split('\n')) {
    const body = raw.trim()
    if (!body) {
      out.push(null)
      continue
    }
    const indent = raw.length - raw.trimStart().length
    const b = BULLET_RE.exec(body)
    const prev = out[out.length - 1]
    if (!b && prev && prev.marker !== null && indent >= prev.indent + 2) {
      prev.content += ` ${body}`
      continue
    }
    out.push(b ? { indent, marker: b[1] ?? '-', content: b[2] ?? '' } : { indent, marker: null, content: body })
  }
  return out
}

export function mdLite(text: string, width: number): MdLine[] {
  const w = Math.max(12, Math.floor(width))
  const maxLevel = Math.max(0, Math.floor((w / 2 - 2) / 2))
  const lines: MdLine[] = []
  for (const b of blocks(text)) {
    if (b === null) {
      const prev = lines[lines.length - 1]
      if (prev && prev.runs.length > 0) lines.push({ lead: '', runs: [] })
      continue
    }
    const indent = '  '.repeat(Math.min(maxLevel, Math.floor(b.indent / 2)))
    if (b.marker !== null) {
      const mark = /^\d/.test(b.marker) ? `${b.marker} ` : '• '
      const lead = indent + mark
      lines.push(...wrapRuns(keyed(b.content), lead, ' '.repeat(lead.length), w))
    } else {
      lines.push(...wrapRuns(inline(b.content), indent, indent, w))
    }
  }
  while (lines.length && lines[lines.length - 1]!.runs.length === 0) lines.pop()
  return lines
}

// One line of text with its inline marks (ticks, bold markers) removed: titles and goals in a row.
export const stripMarks = (text: string) => inline(text).map(r => r.text).join('')

export const lineText = (l: MdLine) => l.lead + l.runs.map(r => r.text).join('')

// The goal as one line: the `- goal:` bullet's text when the summary opens with one, else its first line.
export function goalLine(summary: string | null): string | null {
  if (!summary || !summary.trim()) return null
  const first = blocks(summary).find((b): b is Block => b !== null)
  if (!first) return null
  const m = first.marker !== null ? /^(?:\*\*goal:\*\*|goal:)\s*([\s\S]*)$/i.exec(first.content) : null
  const text = m ? m[1] ?? '' : first.content
  return inline(text).map(r => r.text).join('').replace(/\s+/g, ' ').trim() || null
}

// -- folding --------------------------------------------------------------------------------------

export type ItemState = 'done' | 'current' | 'pending'
export type FoldRow =
  | { kind: 'item'; index: number }
  | { kind: 'done'; from: number; to: number }
  | { kind: 'later'; from: number; to: number }

// Done items and later items fold separately. A run of two or more done items folds into one row. Later
// items fold only when three or more are pending: the next one stays in view, the rest fold. The current
// item, and anything not done that sits before it, always show.
export function fold<T>(items: readonly T[], stateOf: (t: T) => ItemState): FoldRow[] {
  const states = items.map(stateOf)
  let anchor = states.indexOf('current')
  if (anchor < 0) {
    const lastDone = states.lastIndexOf('done')
    anchor = states.findIndex((s, i) => i > lastDone && s === 'pending')
  }
  const pending = states.flatMap((s, i) => (s === 'pending' && i > anchor ? [i] : []))
  const foldLater = pending.length >= 3
  // 'done' and 'later' mark what may fold; anything else always shows.
  const kinds = states.map((s, i): 'done' | 'later' | null =>
    s === 'done' ? 'done' : foldLater && i > anchor && i !== pending[0] && s === 'pending' ? 'later' : null)
  const rows: FoldRow[] = []
  let i = 0
  while (i < states.length) {
    const kind = kinds[i]
    if (!kind) {
      rows.push({ kind: 'item', index: i })
      i++
      continue
    }
    let j = i
    while (j + 1 < states.length && kinds[j + 1] === kind) j++
    if (j === i) rows.push({ kind: 'item', index: i })
    else rows.push({ kind, from: i, to: j })
    i = j + 1
  }
  return rows
}

// -- computed rows --------------------------------------------------------------------------------
// The mod API has no titled border or divider element, so both are text rows of a computed width.

// A titled divider inside a card: `── <title>[ · <right>] ─…`, exactly `width` columns. A title too long is clipped
// with `…`; the row keeps at least `── ` … ` ──`.
export function dividerLine(title: string, right: string | undefined, width: number) {
  const tail = right ? ` · ${right}` : ''
  const max = Math.max(1, width - 6)
  const label = clip(clip(title, Math.max(1, max - tail.length)) + tail, max)
  return `── ${label} `.padEnd(width, '─')
}

// A section heading outside the cards: `━━ <TITLE> ━…`, exactly `width` columns.
export const headingLine = (title: string, width: number) =>
  `━━ ${clip(title.toUpperCase(), Math.max(1, width - 6))} `.padEnd(width, '━')

// -- bars -----------------------------------------------------------------------------------------

export const BAR_MIN = 10
export const BAR_MAX = 24

export function barLayout(avail: number, bars: readonly { label: string; tail: string }[]) {
  const labelW = Math.max(0, ...bars.map(b => b.label.length)) + 2
  const tailW = Math.max(0, ...bars.map(b => b.tail.length))
  const barW = clamp(avail - labelW - 2 - tailW, BAR_MIN, BAR_MAX)
  return { labelW, barW, tailW }
}

// The width of an agent's bar in a row that has no Overall/Steps bars (the Project agents card): the row is a 2-column indent,
// the bar, two spaces and a 4-column tail, in `avail` columns.
export const nestedBarW = (avail: number) => barLayout(avail, [{ label: '', tail: ' 99%' }]).barW

export const barCells = (percent: number, barW: number) => clamp(Math.round((percent / 100) * barW), 0, barW)

export const stepsTail = (percent: number, done: number, total: number) => `${done}/${total} · ${percent}%`

export const overallTail = (percent: number, estimate: boolean) =>
  `${percent}%`.padStart(4) + (estimate ? '  estimate' : '')

// A running agent's self-reported progress: an integer 0-99, anything else counts as not reported.
export const agentPct = (r: StatusRole): number | null =>
  typeof r.pct === 'number' && Number.isInteger(r.pct) && r.pct >= 0 && r.pct <= 99 ? r.pct : null

export const agentPctTail = (p: number) => `${p}%`.padStart(4)

// Gradient ends and the moving highlight of an agent's progress bar.
type Palette = { dark: number[]; light: number[]; glow: number[] }
const GREEN: Palette = { dark: [0x16, 0xa3, 0x4a], light: [0x4a, 0xde, 0x80], glow: [0xe0, 0xff, 0xec] } // #16a34a #4ade80 #e0ffec
// By role base name; the colours of the `color:` in each plugin/agents/<role>.md.
// A running agent at 0% (or a fresh spawn): the whole track shimmers in grey, as before 2026-11-27.
export const GREY: Palette = { dark: [0x3a, 0x3a, 0x3a], light: [0x55, 0x55, 0x55], glow: [0x8a, 0x8a, 0x8a] }

const PALETTES: Record<string, Palette> = {
  implementer: GREEN,
  planner: { dark: [0x93, 0x33, 0xea], light: [0xc0, 0x84, 0xfc], glow: [0xf3, 0xe8, 0xff] }, // #9333ea #c084fc #f3e8ff
  'code-reviewer': { dark: [0x08, 0x91, 0xb2], light: [0x22, 0xd3, 0xee], glow: [0xe0, 0xfb, 0xff] }, // #0891b2 #22d3ee #e0fbff
  'security-reviewer': { dark: [0xdc, 0x26, 0x26], light: [0xf8, 0x71, 0x71], glow: [0xff, 0xe4, 0xe4] }, // #dc2626 #f87171 #ffe4e4
  'plan-reviewer': { dark: [0xca, 0x8a, 0x04], light: [0xfa, 0xcc, 0x15], glow: [0xff, 0xf9, 0xdb] }, // #ca8a04 #facc15 #fff9db
  director: { dark: [0xc0, 0x26, 0xd3], light: [0xe8, 0x79, 0xf9], glow: [0xfd, 0xf0, 0xff] }, // #c026d3 #e879f9 #fdf0ff
}

export function agentPalette(role: string | null): Palette {
  const base = (role ?? '').split(':')[0] ?? ''
  return Object.hasOwn(PALETTES, base) ? PALETTES[base]! : GREEN
}

const RADIUS = 3.5

const hex = (rgb: number[]) => `#${rgb.map(c => Math.round(c).toString(16).padStart(2, '0')).join('')}`
const mix = (a: number[], b: number[], t: number) => a.map((c, i) => c + ((b[i] ?? c) - c) * t)

// One colour per filled cell: a left→right gradient in the palette (green by default) with a highlight moving one cell per frame,
// period `filled + 6`.
export function shimmer(filled: number, frame: number, palette: Palette = GREEN): string[] {
  if (filled <= 0) return []
  const period = filled + 6
  const pos = (((frame % period) + period) % period) - 3
  return Array.from({ length: filled }, (_, i) => {
    const base = mix(palette.dark, palette.light, filled === 1 ? 0 : i / (filled - 1))
    const glow = Math.max(0, 1 - Math.abs(i - pos) / RADIUS)
    return hex(mix(base, palette.glow, glow * 0.85))
  })
}

// -- questions ------------------------------------------------------------------------------------

// The text a wake sends: fixed, no answer in it. The agent reads the answers with `orch`.
export const WAKE_TEXT =
  'orch-pane: the user answered parked questions. Read the answers with `orch status --json` (the questions block, history) or the task\'s questions.md, then carry on.'

// The wake after a changed answer: fixed too, naming only the question. `orch checkpoint` prints what changed.
export const CHANGE_WAKE_TEXT = (qid: string) =>
  `orch-pane: the user changed the answer to ${qid}. Run \`orch checkpoint\` and follow SKILL.md § Checkpoints and questions on changed answers.`

// The prompt the "Move memory to orch lessons" row sends: fixed, so the session loads the skill and nothing else rides in it.
export const MEMORY_PROMPT =
  'orch-pane: the user pressed "Move memory to orch lessons". Load the `orch:memory` skill and go through Claude\'s auto-memory for this project with the user, asking before every change.'

// `orch memory status --json`: is auto-memory off for this project (its local settings file says false), and what else
// the other sources say. A reading that is not the CLI's shape reads as "on, nothing to add".
export type MemoryState = { off: boolean; note: string | null }
export function memoryStateOf(stdout: string): MemoryState | null {
  let rep: { settings?: { source?: unknown; value?: unknown }[]; live?: { state?: unknown } }
  try { rep = JSON.parse(stdout) } catch { return null }
  if (!rep || !Array.isArray(rep.settings)) return null
  const value = (source: string) => rep.settings!.find(s => s.source === source)?.value
  const off = value('project local') === 'false'
  const elsewhere = ['project shared', 'global'].filter(src => value(src) === 'false')
  const parts: string[] = []
  if (elsewhere.length > 0) parts.push(`also off in: ${elsewhere.join(', ')}`)
  if (typeof rep.live?.state === 'string') parts.push(`live check: ${rep.live.state}`)
  return { off, note: parts.length > 0 ? parts.join('; ') : null }
}

export const NO_DRAFT: Draft = { pick: null, custom: null, confirmed: false, skipped: false, group: null, answer: null }

// A question that cannot be undone: nothing is preselected for it, and Accept and auto-answer leave it alone.
export const isCritical = (q: StatusQuestion) => q.reversible === 'no'

export const recommendedOf = (q: StatusQuestion): StatusOption | undefined => q.options.find(o => o.recommended)

// Whether the entry carries its options. `compact` and `minimal` entries (a long list's tail) do not.
export const hasOptions = (q: StatusQuestion) => (q.detail ?? 'full') === 'full'

// The last option of every question: pause it. Sending it records the answer "Hold on". It is never preselected,
// never taken by Accept and never by an auto-answer.
export const HOLD_LABEL = 'Hold on'
export const HOLD_NOTE = 'Pause this question; nothing changes until you come back to it.'

// A question that already has an option of that name keeps its own, with its own explanation.
export const needsHoldRow = (q: StatusQuestion) => !q.options.some(o => o.label.trim().toLowerCase() === HOLD_LABEL.toLowerCase())

// A multi-select question's answer: the chosen labels joined by `|` (a label never holds one), as `orch answers` expects.
export const MULTI_SEP = '|'
export const isMulti = (q: StatusQuestion) => q.multi === true

const chosenOf = (pick: string | null | undefined): string[] => (pick ?? '').split(MULTI_SEP).filter(Boolean)

const isOption = (q: StatusQuestion, label: string) =>
  isMulti(q)
    ? (label === HOLD_LABEL || (chosenOf(label).length > 0 && chosenOf(label).every(l => q.options.some(o => o.label === l))))
    : label === HOLD_LABEL || q.options.some(o => o.label === label)

// A pick after pressing `label` on a multi-select question: toggles it in the set; Hold on stands alone.
export function togglePick(current: string | null | undefined, label: string): string | null {
  if (label === HOLD_LABEL) return current === HOLD_LABEL ? null : HOLD_LABEL
  const set = chosenOf(current).filter(l => l !== HOLD_LABEL)
  const next = set.includes(label) ? set.filter(l => l !== label) : [...set, label]
  return next.length > 0 ? next.join(MULTI_SEP) : null
}

// Whether an option shows as chosen.
export const isChosen = (q: StatusQuestion, d: Draft | undefined, label: string): boolean =>
  isMulti(q) ? chosenOf(pickedLabel(q, d)).includes(label) : pickedLabel(q, d) === label

// What Next would record: the typed text, else the picked option, else the recommended one (never for a critical question).
export function answerOf(q: StatusQuestion, d: Draft | undefined): string | null {
  const typed = isMulti(q) ? undefined : d?.custom?.trim()   // orch refuses free text on a multi-select question
  if (typed) return typed
  if (d?.pick && isOption(q, d.pick)) return d.pick
  if (isCritical(q) || isMulti(q)) return null
  return recommendedOf(q)?.label ?? null
}

// The option that shows as chosen: none when a typed answer is in use.
export function pickedLabel(q: StatusQuestion, d: Draft | undefined): string | null {
  if (d?.custom?.trim()) return null
  return answerOf(q, d)
}

// An option's line under its label: its explanation, else the stated reason it has none.
export const optionNote = (o: StatusOption) =>
  o.kind === 'explanation' && o.text ? o.text : `No explanation: ${o.text ?? 'not given'}`

// "blocks step 5 · can be changed later".
export function metaText(q: StatusQuestion): string {
  const b = (q.blocks ?? 'all').trim().toLowerCase()
  const blocks = b === 'all' || b === '' ? 'blocks everything' : b === 'none' ? 'blocks nothing' : `blocks step ${q.blocks}`
  const rev = q.reversible === 'yes' ? 'can be changed later' : q.reversible === 'no' ? 'cannot be undone' : 'may not be undoable'
  return `${blocks} · ${rev}`
}

// The next question to ask after `from`: open, not confirmed, not skipped; the rest of the queue first, then the start.
export function nextInQueue(order: readonly string[], drafts: Record<string, Draft> | undefined, from: string | null): string | null {
  const ok = (id: string) => id !== from && !drafts?.[id]?.confirmed && !drafts?.[id]?.skipped
  const at = from === null ? -1 : order.indexOf(from)
  return order.slice(at + 1).find(ok) ?? order.slice(0, Math.max(0, at)).find(ok) ?? null
}

// `orch answers` argv for one task: every answer an element of its own, after `--` so none reads as a flag.
export function answersArgv(windows: boolean, orch: string, taskId: string, pairs: readonly [string, string][], auto: boolean): string[] {
  return [
    ...(windows ? ['python'] : []), orch, 'answers', '-t', taskId, ...(auto ? ['--auto', '--as', 'orch-pane'] : ['--via', 'pane']),
    '--', ...pairs.flatMap(([id, text]) => [id, text]),
  ]
}

// `orch answer --change` for one sent question: the new answer is an element of its own, after `--`.
export function changeArgv(windows: boolean, orch: string, taskId: string, qid: string, text: string): string[] {
  return [...(windows ? ['python'] : []), orch, 'answer', '-t', taskId, '--change', '--via', 'pane', '--', qid, text]
}

// "Q3 is open: answer it without --change" and "no question Q3" name a change whose question is no longer a sent one.
export function staleChange(stderr: string): string | null {
  const m = /\b(Q\d+) is open:|no question (Q\d+)/.exec(stderr)
  return m ? (m[1] ?? m[2] ?? null) : null
}

// "Q3 is answered, not open; nothing written" names a draft that went stale; "no question Q3" too.
export function staleQuestion(stderr: string): string | null {
  const m = /\b(Q\d+) is \w+, not open|no question (Q\d+)/.exec(stderr)
  return m ? (m[1] ?? m[2] ?? null) : null
}

// Open questions an auto-answer may take: shown (as the CLI sees it), reversible, a recommendation to take, options
// loaded, no draft of the person's.
export function autoPairs(open: readonly StatusQuestion[], drafts: Record<string, Draft> | undefined): [string, string][] {
  return open.flatMap((q): [string, string][] => {
    const rec = recommendedOf(q)
    const d = drafts?.[q.id]
    const touched = d && (d.confirmed || d.pick !== null || d.custom !== null || d.skipped)
    return q.status === 'open' && visibilityOf(q) === 'shown' && q.reversible === 'yes' && !isMulti(q) && hasOptions(q) && rec && !touched
      ? [[q.id, rec.label]] : []
  })
}

// Questions Accept would confirm: open, not critical, with a recommendation, not already confirmed.
export const acceptable = (q: StatusQuestion, drafts: Record<string, Draft> | undefined) =>
  q.status === 'open' && !isCritical(q) && !isMulti(q) && hasOptions(q) && recommendedOf(q) !== undefined && !drafts?.[q.id]?.confirmed

export const confirmedOf = (drafts: Record<string, Draft> | undefined) =>
  Object.entries(drafts ?? {}).filter(([, d]) => d.confirmed && d.answer)

// -- dependent questions --------------------------------------------------------------------------
// `orch status` says what is shown from the answers on disk. The pane refines it with its drafts, so a pick on a
// parent reveals the follow-ups before anything is sent. An orch from before this has neither field: all shown.

export const visibilityOf = (q: StatusQuestion): Visibility => q.visibility ?? 'shown'

export const isSent = (q: StatusQuestion) => q.status === 'answered' || q.status === 'assumed'

const isHold = (answer: string) => answer.trim().toLowerCase() === HOLD_LABEL.toLowerCase()

// The labels an answer chooses: a multi-select one's parts, else the whole answer.
const partsOf = (q: StatusQuestion, answer: string) => (isMulti(q) ? answer.split(MULTI_SEP).map(p => p.trim()) : [answer])

const holds = (parent: StatusQuestion, answer: string, any: readonly string[]) => partsOf(parent, answer).some(p => any.includes(p))

// Whether no other listed open question is left to ask after `id`: only then does a Send take the one in view as it
// stands, its preselection included.
export const isLastToAsk = (openIds: readonly string[], drafts: Record<string, Draft> | undefined, id: string) =>
  nextInQueue(openIds, drafts, id) === null

// What an open parent's answer counts as: the confirmed one; with the question in view (or a follow-up of it), what
// Next would record, the preselection too; else a pick or typed text. Null: not decided yet.
function countedAnswer(p: StatusQuestion, d: Draft | undefined, inView: boolean): string | null {
  if (d?.confirmed) return d.answer
  if (inView) return answerOf(p, d)
  const typed = isMulti(p) ? undefined : d?.custom?.trim()
  if (typed) return typed
  return d?.pick && (!hasOptions(p) || isOption(p, d.pick)) ? d.pick : null
}

// Every open question's visibility under the drafts. Lowest number first: a parent always has the lower one.
export function paneStates(list: readonly StatusQuestion[], drafts: Record<string, Draft> | undefined, currentId: string | null,
  sent: readonly StatusQuestion[] = []): Map<string, Visibility> {
  const open = new Map(list.filter(q => q.status === 'open').map(q => [q.id, q]))
  const done = new Map(sent.map(q => [q.id, q]))
  const states = new Map<string, Visibility>()
  // The question in view and the ones it follows: their preselections count, so a follow-up opened from the list stays.
  const inView = new Set<string>()
  const view = (id: string) => {
    if (inView.has(id)) return
    inView.add(id)
    for (const c of open.get(id)?.show_if ?? []) view(c.id)
  }
  if (currentId !== null) view(currentId)
  const stateOf = (q: StatusQuestion): Visibility => {
    const server = visibilityOf(q)
    if (server !== 'hidden') return server
    let refined = false
    let result: Visibility = 'shown'
    for (const c of q.show_if ?? []) {
      const p = open.get(c.id)
      let verdict: Visibility = 'shown'   // a sent parent: the CLI has settled it, unless it holds the question
      if (p) {
        refined = true
        verdict = states.get(p.id) ?? 'hidden'
        if (verdict === 'shown') {
          const a = countedAnswer(p, drafts?.[p.id], inView.has(p.id))
          verdict = a === null || isHold(a) ? 'hidden' : holds(p, a, c.any) ? 'shown' : 'not_needed'
        }
      } else if (isHold(done.get(c.id)?.answer ?? '')) verdict = 'hidden'
      if (verdict === 'not_needed') return 'not_needed'
      if (verdict === 'hidden') result = 'hidden'
    }
    // No open parent for the drafts to speak for: the CLI's word stands.
    return refined ? result : server
  }
  for (const q of [...open.values()].sort((a, b) => a.n - b.n)) states.set(q.id, stateOf(q))
  return states
}

export const paneVisibility = (q: StatusQuestion, list: readonly StatusQuestion[], drafts: Record<string, Draft> | undefined,
  currentId: string | null, sent: readonly StatusQuestion[] = []): Visibility =>
  paneStates(list.some(x => x.id === q.id) ? list : [...list, q], drafts, currentId, sent).get(q.id) ?? visibilityOf(q)

// An open list as orch will print it once `answers` are on disk: their questions are gone, and a follow-up they show is
// shown. One they rule out is left to orch to say (it may match a loosely typed label), so no draft of it is dropped on
// this list's word. `drawn`: the list is only drawn and sent from, never kept; there such a follow-up counts as not
// needed until orch has spoken, or the drafts of its other parents would offer it once its parent has left the list.
export function afterAnswers(list: readonly StatusQuestion[], answers: Record<string, string> | undefined,
  sent: readonly StatusQuestion[] = [], drawn = false): StatusQuestion[] {
  const isIn = (q: StatusQuestion) => answers?.[q.id] !== undefined
  if (!list.some(isIn)) return [...list]
  const taken = Object.fromEntries(Object.entries(answers ?? {}).map(([id, answer]) => [id, { ...NO_DRAFT, confirmed: true, answer }]))
  const states = paneStates(list, taken, null, sent)
  return list.filter(q => !isIn(q)).map(q => {
    const state = states.get(q.id)
    return state === 'shown' || (drawn && state === 'not_needed') ? { ...q, visibility: state } : q
  })
}

// The written answers a status read that began with `seen` has not covered.
export const withoutWritten = (now: QState['written'], seen: QState['written']): QState['written'] =>
  Object.fromEntries(Object.entries(now).flatMap(([taskId, answers]) => {
    const left = Object.entries(answers).filter(([id, text]) => seen[taskId]?.[id] !== text)
    return left.length > 0 ? [[taskId, Object.fromEntries(left)]] : []
  }))

// Whether `text`, as typed, is the `stored` answer: orch maps a loosely typed label to the label (case, spacing, a final
// `.` or `!`), and the status clips a long answer with an ellipsis.
export function sameAnswer(stored: string | null | undefined, text: string): boolean {
  if (!stored) return false
  const key = (a: string) => a.split(/\s+/).filter(Boolean).join(' ').toLowerCase()
  const bare = (a: string) => a.replace(/[.!\s]+$/, '')
  const [a, b] = [key(stored), key(text)]
  return bare(a) === bare(b) || (a.endsWith('…') && b.startsWith(a.slice(0, -1)))
}

// How many of a group's newest sent questions the list always holds.
export const SENT_ROWS = 5

// The rows of the list, and what Previous and Next move over, by number: the shown open questions, the group's newest
// sent ones, the sent parents of any listed question, and the sent ones named in `pinned`.
export function navList(list: readonly StatusQuestion[], history: readonly StatusQuestion[], group: string | null,
  drafts: Record<string, Draft> | undefined, pinned: readonly (string | null)[], currentId: string | null): StatusQuestion[] {
  const states = paneStates(list, drafts, currentId, history)
  const mine = history.filter(h => isSent(h) && (h.group ?? UNGROUPED) === group)
  const byId = new Map(mine.map(h => [h.id, h]))
  const keep = new Set([...mine.slice(0, SENT_ROWS).map(h => h.id), ...pinned.flatMap(id => (id !== null && byId.has(id) ? [id] : []))])
  const rows = [...list.filter(q => states.get(q.id) === 'shown'), ...mine.filter(h => keep.has(h.id))]
  // Grows while it is walked, so a parent's parent joins too.
  for (const row of rows) {
    for (const c of row.show_if ?? []) {
      const parent = byId.get(c.id)
      if (parent && !keep.has(parent.id)) {
        keep.add(parent.id)
        rows.push(parent)
      }
    }
  }
  return rows.sort((a, b) => a.n - b.n)
}

// What a Send takes: the confirmed answers, and `current`'s (counted as confirmed) when it is given, leaving out a
// question those answers do not themselves show.
export function sendPairs(known: readonly StatusQuestion[], drafts: Record<string, Draft> | undefined,
  current: StatusQuestion | null = null, sent: readonly StatusQuestion[] = []): [string, string][] {
  const taken: Record<string, Draft> = Object.fromEntries(confirmedOf(drafts))
  const answer = current && !taken[current.id] ? answerOf(current, drafts?.[current.id]) : null
  if (current && answer !== null) taken[current.id] = { ...NO_DRAFT, confirmed: true, answer }
  const states = paneStates(known, taken, null, sent)
  return Object.entries(taken).flatMap(([id, d]): [string, string][] => ((states.get(id) ?? 'shown') === 'shown' && d.answer ? [[id, d.answer]] : []))
}

// The first open parent of `q` whose answer is not confirmed: what a follow-up waits for before it can be sent.
export const unconfirmedParent = (q: StatusQuestion, known: readonly StatusQuestion[], drafts: Record<string, Draft> | undefined) =>
  (q.show_if ?? []).flatMap(c => known.filter(p => p.id === c.id && p.status === 'open' && !drafts?.[p.id]?.confirmed))[0]

export type RowKind = 'sent' | 'ready' | 'open'

// `ready`: the ids a Send would take now.
export const kindOf = (q: StatusQuestion, ready: ReadonlySet<string>): RowKind =>
  q.status !== 'open' ? 'sent' : ready.has(q.id) ? 'ready' : 'open'

// The window of a long list around the row in view.
export function listWindow(count: number, at: number, size: number) {
  const start = clamp(at - 3, 0, Math.max(0, count - size))
  return { start, end: Math.min(count, start + size) }
}

// "Asked because you chose "Add a limit" in Question 7." for a question an earlier answer brought up.
export function asksBecause(q: StatusQuestion, open: readonly StatusQuestion[], history: readonly StatusQuestion[],
  drafts: Record<string, Draft> | undefined, currentId: string | null): string | null {
  const entries = new Map([...history, ...open].map(x => [x.id, x]))
  const parts = (q.show_if ?? []).flatMap(c => {
    const p = entries.get(c.id)
    const answer = !p ? null : p.status === 'open' ? countedAnswer(p, drafts?.[p.id], p.id === currentId || q.id === currentId) : p.answer
    const label = (p && answer ? partsOf(p, answer).find(x => c.any.includes(x)) : undefined) ?? (c.any.length === 1 ? c.any[0] : undefined)
    return label ? [`"${label}" in Question ${c.id.slice(1)}`] : []
  })
  return parts.length > 0 ? `Asked because you chose ${parts.join(' and ')}.` : null
}

export const answerText = (q: StatusQuestion, answer: string) => partsOf(q, answer).join(', ')

// What changing the sent question `q` to `answer` would do to its direct follow-ups.
export function changeEffects(q: StatusQuestion, answer: string, open: readonly StatusQuestion[], history: readonly StatusQuestion[]): string[] {
  const entries = new Map([...history, ...open].map(x => [x.id, x]))
  const holdsNow = (c: ShowIf) => {
    const p = entries.get(c.id)
    return p !== undefined && isSent(p) && !isHold(p.answer ?? '') && holds(p, p.answer ?? '', c.any)
  }
  const says = (what: string, n: number) => [`Choosing "${answerText(q, answer)}" ${what} Question ${n}.`]
  return [...entries.values()].sort((a, b) => a.n - b.n).flatMap(child => {
    const own = child.show_if?.find(c => c.id === q.id)
    if (!own || child.status === 'withdrawn') return []
    const keeps = !isHold(answer) && holds(q, answer, own.any)
    const gone = visibilityOf(child) === 'not_needed'
    if (!gone && !keeps) return says('removes', child.n)
    if (gone && keeps && (child.show_if ?? []).every(c => c.id === q.id || holdsNow(c))) return says('brings back', child.n)
    return []
  })
}

// The answer the change view would send: the typed text, else the picked option. Null: nothing picked.
export function changeAnswerOf(q: StatusQuestion, c: ChangeDraft | undefined): string | null {
  return (isMulti(q) ? undefined : c?.custom?.trim()) || c?.pick || null
}

// Whether `answer` differs from the sent one; a multi-select answer is a set.
export function differs(q: StatusQuestion, answer: string): boolean {
  const key = (a: string) => (isMulti(q) ? partsOf(q, a).sort().join(MULTI_SEP) : a)
  return key(answer) !== key(q.answer ?? '')
}

// A sent question as drawn: the entry fetched in full (with its options) while it still describes the same answer.
export function sentEntry(listed: StatusQuestion, full: StatusQuestion | undefined): StatusQuestion {
  const same = full !== undefined && hasOptions(full) && full.status === listed.status && full.answered === listed.answered
    && full.changed === listed.changed && (full.old_answers?.length ?? 0) === (listed.old_answers?.length ?? 0)
  return same ? { ...full, visibility: listed.visibility } : listed
}

// -- compaction -----------------------------------------------------------------------------------

// The tool the model calls to ask for a compaction: `mcp__<plugin>__<name>`.
export const COMPACT_TOOL = 'compact_when_idle'
export const COMPACT_TOOL_FULL = `mcp__orch__${COMPACT_TOOL}`

// Fixed texts, none carrying a caller's words. After a requested compaction the agent is woken once, to re-read
// its state from orch.
export const COMPACT_WAKE_TEXT =
  'orch-pane: the conversation was compacted at your request. Re-read the task state with `orch resume` (or `orch status --json`) and carry on.'
export const COMPACT_SEND_NOTE =
  'Keep the task state, the parked questions and the answers just recorded; read them back with `orch` rather than from memory.'

// Why a compaction must wait: a subagent runs, or a spawn was recorded and has not returned. Only tasks of this
// folder or session count. Null when nothing runs.
export function busyReason(tasks: readonly StatusTask[]): string | null {
  for (const t of tasks.filter(x => isMine(x) && isRunning(x))) {
    const roles = t.running.roles.map(r => r.role ?? '?')
    const spawn = t.running.last_spawn
    return roles.length > 0
      ? `a subagent is running (${roles.join(', ')}; task ${t.id})`
      : `${spawn?.role ?? 'a subagent'} was spawned and has not returned (task ${t.id})`
  }
  return null
}

export const HISTORY_PAGE = 10

// Answered and assumed questions matching a search (topic, text, group and answer), in the given order.
export function historyRows(history: readonly StatusQuestion[], needle: string): StatusQuestion[] {
  const n = needle.trim().toLowerCase()
  return history
    .filter(q => q.status === 'answered' || q.status === 'assumed')
    .filter(q => !n || `${q.topic ?? ''} ${q.text} ${q.group ?? ''} ${q.answer ?? ''}`.toLowerCase().includes(n))
}

export const pageCount = (n: number, size = HISTORY_PAGE) => Math.max(1, Math.ceil(n / size))

export const groupKey = (taskId: string, group: string) => `${taskId}\n${group}`

// What `orch status --json` calls the questions that have no group.
export const UNGROUPED = '(ungrouped)'

// The group being answered: that of a question opened from History (`pinned`), else the one the person picked while it
// still has open questions, else the data's first.
export function activeGroupOf(t: StatusTask, picked: string | null, pinned: string | null = null): string | null {
  const qq = t.questions
  if (!qq) return null
  if (pinned !== null) return pinned
  const open = (label: string) => qq.groups.some(g => g.label === label && g.counts.open > 0)
  return picked !== null && open(picked) ? picked : qq.open_group
}

// The active group's open questions: the status block's own, or the ones fetched for that group. An entry drawn
// without its options (a long list's tail) is replaced by its full entry once one was fetched for it.
export function openListOf(t: StatusTask, picked: string | null, fetched: Record<string, StatusQuestion[]>,
  full: Record<string, StatusQuestion> = {}, pinned: string | null = null): StatusQuestion[] {
  const qq = t.questions
  const label = activeGroupOf(t, picked, pinned)
  if (!qq || label === null) return []
  const list = label === qq.open_group ? qq.open : fetched[groupKey(t.id, label)] ?? []
  // The fetched entry stands in only for the same status; what is shown and what was answered before stay the list's.
  return list.map(e => {
    const f = hasOptions(e) ? undefined : full[groupKey(t.id, e.id)]
    return f && f.status === e.status ? { ...f, visibility: e.visibility, old_answers: e.old_answers?.length ? e.old_answers : f.old_answers } : e
  })
}

// Where `--question-skip` should start to give the open question and the next one their options: the index in the
// group's list of the first of them that lacks them, or null when both have theirs.
export function skipFor(list: readonly StatusQuestion[], order: readonly string[], drafts: Record<string, Draft> | undefined,
  current: string | null): number | null {
  const next = current === null ? null : nextInQueue(order, drafts, current)
  const lacking = [current, next].flatMap(id => (id === null ? [] : list.flatMap((q, i) => (q.id === id && !hasOptions(q) ? [i] : []))))
  return lacking.length === 0 ? null : Math.min(...lacking)
}

// The question in view: the wanted row while it is listed (a sent one only when the person went to it, `viewing`),
// else the first open one still to ask.
export function pickCurrent(nav: readonly StatusQuestion[], drafts: Record<string, Draft> | undefined, wanted: string | null,
  viewing: string | null = null): string | null {
  const row = nav.find(q => q.id === wanted)
  if (row && (row.status === 'open' || row.id === viewing)) return row.id
  return nextInQueue(nav.filter(q => q.status === 'open').map(q => q.id), drafts, null)
}

// -- model helpers --------------------------------------------------------------------------------

// cyrb53: a 53-bit string hash; a cache key, not a security use. The prefix names the prompt version.
export function textKey(text: string): string {
  let h1 = 0xdeadbeef
  let h2 = 0x41c6ce57
  for (let i = 0; i < text.length; i++) {
    const ch = text.charCodeAt(i)
    h1 = Math.imul(h1 ^ ch, 2654435761)
    h2 = Math.imul(h2 ^ ch, 1597334677)
  }
  h1 = Math.imul(h1 ^ (h1 >>> 16), 2246822507) ^ Math.imul(h2 ^ (h2 >>> 13), 3266489909)
  h2 = Math.imul(h2 ^ (h2 >>> 16), 2246822507) ^ Math.imul(h1 ^ (h1 >>> 13), 3266489909)
  const n = 4294967296 * (2097151 & h2) + (h1 >>> 0)
  return `p1-${n.toString(16).padStart(14, '0')}`
}

// What a plain-language summary is asked about, and so what its cache key covers.
export const plainInput = (kind: 'goal' | 'milestone' | 'step', title: string | null, summary: string) =>
  `${kind}${title ? `: ${title}` : ''}\n\n${summary}`

const ITEM_CLIP = 160

type Lean = Omit<StatusTask, 'task_dir' | 'repo_path' | 'worktree' | 'driver'>

function lean(t: StatusTask, items: 'full' | 'clip' | 'none'): Lean {
  const { task_dir: _d, repo_path: _r, worktree: _w, driver: _s, ...rest } = t as StatusTask & Record<string, unknown>
  const cut = (s: string | null) => (items === 'full' || s === null ? s : items === 'clip' ? clip(s, ITEM_CLIP) : null)
  return {
    ...rest,
    // The parked questions are answered in the pane, not through Ask: only their counts go to the model.
    questions: t.questions ? { counts: t.questions.counts } : undefined,
    steps: { ...t.steps, items: t.steps.items.map(s => ({ ...s, summary: cut(s.summary) })) },
    milestones: t.milestones
      ? { ...t.milestones, items: t.milestones.items.map(m => ({ ...m, summary: cut(m.summary) })) }
      : null,
  } as Lean
}

// The status of the shown tasks for the Ask prompt, bounded by `limit` characters.
export function askContext(tasks: readonly StatusTask[], limit = 60000): string {
  let last = ''
  for (const items of ['full', 'clip', 'none'] as const) {
    last = JSON.stringify(tasks.map(t => lean(t, items)))
    if (last.length <= limit) return last
  }
  return last
}

// -- session settings (fresh start, instructions) -------------------------------------------------------
// The ten settings of the More tab's Session section. Each is read with `orch setting get` and changed with `orch setting set`;
// the CLI is the truth, the pane only shows the value and presses to the next one.

export const FRESH_NAMES: FreshName[] = ['fresh_resume', 'fresh_checkpoint', 'fresh_adhoc', 'fresh_threshold_k', 'fresh_boundary', 'fresh_boundary_k', 'instructions', 'session_tracking', 'outline_reads', 'compact_grep']
// The value of each (null until a read gave one): a word, or a threshold in thousands of tokens.
export const NO_FRESH: FreshSettings = {
  fresh_resume: null, fresh_checkpoint: null, fresh_adhoc: null, fresh_threshold_k: null, fresh_boundary: null, fresh_boundary_k: null, instructions: null, session_tracking: null, outline_reads: null, compact_grep: null,
}

type FreshK = 'fresh_threshold_k' | 'fresh_boundary_k'
const isK = (name: FreshName): name is FreshK => name === 'fresh_threshold_k' || name === 'fresh_boundary_k'
// The words each setting allows, in the order a press cycles through them; the thresholds have presets instead.
const FRESH_WORDS: Record<Exclude<FreshName, FreshK>, string[]> = {
  fresh_resume: ['off', 'suggest', 'auto'],
  fresh_checkpoint: ['off', 'suggest', 'auto'],
  fresh_adhoc: ['on', 'off'],
  fresh_boundary: ['off', 'suggest', 'auto'],
  instructions: ['inject', 'file'],
  session_tracking: ['on', 'off'],
  outline_reads: ['on', 'off'],
  compact_grep: ['on', 'off'],
}
const FRESH_THRESHOLDS: Record<FreshK, number[]> = { fresh_threshold_k: [150, 250, 400], fresh_boundary_k: [100, 150, 250] }

// `orch setting get <name>`'s stdout; null when it is not a value of that setting.
export function parseFresh(name: FreshName, stdout: string): string | number | null {
  const text = stdout.trim()
  if (isK(name)) return /^[0-9]{1,4}$/.test(text) ? Number(text) : null
  return FRESH_WORDS[name].includes(text) ? text : null
}

// The value the next press sets: the next word; a threshold goes to the first preset above it, past the last to the first.
export function nextFresh(name: FreshName, current: string | number | null): string {
  if (isK(name)) {
    const presets = FRESH_THRESHOLDS[name]
    const n = typeof current === 'number' ? current : Number(current)
    const above = Number.isFinite(n) ? presets.find(s => s > n) : undefined
    return String(above ?? presets[0]!)
  }
  const words = FRESH_WORDS[name]
  return words[(words.indexOf(String(current)) + 1) % words.length]!
}

// -- sessions that are not orch tasks ------------------------------------------------------------------
// `orch status --json` lists the terminal sessions that drive no task (`sessions`, absent on an older orch). The pane draws each
// as a folded card with the badge below; this session's first, the rest of this repo (all of them with `all`) after, five at most.

export const SESSION_BADGE = 'not orchestrated'
export const SESSIONS_SHOWN = 5
// The prompt `Make it an orch task` sends: fixed, so the session creates the task the way the orchestrate skill's step 3 says.
export const PROMOTE_TEXT =
  'orch-pane: the user pressed "Make it an orch task". Load the `orch:orchestrate` skill and create the task for the work of this conversation as its step 3 says (`orch init`; the request is what this conversation has been doing). Tell the user the task name, then carry on as the orchestrator.'

export function splitSessions(sessions: readonly StatusSession[] | undefined, all: boolean): { session: StatusSession[]; rest: StatusSession[]; more: number } {
  const list = Array.isArray(sessions) ? sessions : []
  const session = list.filter(s => s.this_session === true)
  const wanted = list.filter(s => s.this_session !== true && (all || s.in_cwd === true))
  return { session, rest: wanted.slice(0, SESSIONS_SHOWN), more: Math.max(0, wanted.length - SESSIONS_SHOWN) }
}

// The one line of a folded session card: its name, and (right of it) the state and age.
export function sessionName(s: StatusSession): string {
  const text = (s.title ?? s.first_prompt ?? s.last_prompt ?? '').replace(/\s+/g, ' ').trim()
  return text || s.id.slice(0, 8)
}
export const sessionState = (s: StatusSession) => (s.live ? 'live' : s.ended ? 'ended' : 'idle')

// -- fresh start ----------------------------------------------------------------------------------------
// A big session starts again from one note orch writes (`$.session.load` with one seed row): on resume with a cold cache, at a
// checkpoint the model asks for (`fresh_when_idle`), or from the pane's button in a session without a task. The note is orch's
// voice, never the user's: it says what happened and how to go back; a task's fresh start names the task to resume and carries
// no messages; one without a task (the button, a resume) carries the user's last few as quotes and names `orch resume --session`.

export const FRESH_TOOL = 'fresh_when_idle'
export const FRESH_TOOL_FULL = `mcp__orch__${FRESH_TOOL}`
export type FreshMode = 'off' | 'suggest' | 'auto'
// D2: up to five of the user's messages, newest last, each cut to 2,000 characters.
export const FRESH_KEEP = 5
export const FRESH_CUT = 2000
// The lowest threshold `orch setting` allows (thousands of tokens): a session below it is never big, whatever the setting says.
export const FRESH_MIN_K = 50
export const FRESH_DEFAULT_K = 250
// The CLI's default for `fresh_boundary_k`: a task boundary counts a session as big from this many thousand tokens.
export const FRESH_BOUNDARY_DEFAULT_K = 100
export const FRESH_SEED_START = 'orch started this conversation fresh to save tokens'
export const FRESH_BUTTON = 'Start fresh with my last messages'

// The wake after a checkpoint's fresh start: fixed, naming only the task.
export const FRESH_WAKE_TEXT = (task: string) =>
  `orch-pane: the conversation was started fresh at your request (fresh_when_idle). Follow orch's note above: run \`orch resume ${task}\` and carry on from its packet.`

// What each entry point does under the settings: resume, checkpoint and boundary follow theirs; the button is never automatic (a
// press is the person's own ask). `clicked`: the person pressed the button, which turns suggest into a swap. An unread setting is off.
export function freshMode(reason: FreshReason, s: FreshSettings, clicked: boolean): FreshMode {
  const value = reason === 'resume' ? s.fresh_resume : reason === 'checkpoint' ? s.fresh_checkpoint : reason === 'boundary' ? s.fresh_boundary
    : s.fresh_adhoc === 'on' ? 'suggest' : 'off'
  if (value !== 'suggest' && value !== 'auto') return 'off'
  return clicked ? 'auto' : value
}

// The threshold in tokens: the setting (thousands; a boundary's own, `fresh_boundary_k`), its default when unread, never below the
// CLI's lowest.
export function freshThreshold(s: FreshSettings, reason: FreshReason = 'checkpoint'): number {
  const [value, fallback] = reason === 'boundary' ? [s.fresh_boundary_k, FRESH_BOUNDARY_DEFAULT_K] : [s.fresh_threshold_k, FRESH_DEFAULT_K]
  return Math.max(FRESH_MIN_K, typeof value === 'number' ? value : fallback) * 1000
}

// The task boundaries orch marks (`orch fresh`): a plan approved, a milestone ended, a task ended, a task started; and a checkpoint.
export type FreshBoundary = 'approved' | 'milestone-end' | 'ended' | 'started' | 'checkpoint'
const FRESH_BOUNDARIES: readonly string[] = ['approved', 'milestone-end', 'ended', 'started', 'checkpoint']
// The agent's recorded decision on a marker (`orch fresh decide`); `keep` never reaches the pane (orch closes the marker itself).
export type FreshAction = 'clear' | 'clear-cold' | 'compact' | 'keep'
export type FreshDecision = { action: FreshAction; reason: string; saved: string[]; keep: string | null; at: string }
// `orch fresh status --json`'s marker: what is due in this session, or null. No `decision`: undecided (the pane leaves it). A
// decision that does not parse reads as none, with `badDecision` set so the reader can say so once.
export type FreshDue = {
  key: string; task: string; boundary: FreshBoundary; milestone: number | string | null; at: string; told: boolean
  decision?: FreshDecision; badDecision?: true
}

// A marker's `decision`: the parsed decision, or undefined when it is not one.
function parseDecision(raw: unknown): FreshDecision | undefined {
  if (!raw || typeof raw !== 'object') return undefined
  const d = raw as Record<string, unknown>
  if (!['clear', 'clear-cold', 'compact', 'keep'].includes(d.action as string)) return undefined
  if (d.keep != null && typeof d.keep !== 'string') return undefined
  if (d.saved != null && (!Array.isArray(d.saved) || d.saved.some(p => typeof p !== 'string'))) return undefined
  return {
    action: d.action as FreshAction, reason: typeof d.reason === 'string' ? d.reason : '',
    saved: Array.isArray(d.saved) ? (d.saved as string[]) : [], keep: typeof d.keep === 'string' ? d.keep : null,
    at: typeof d.at === 'string' ? d.at : '',
  }
}

// `orch fresh status --json`'s stdout: the due marker, `null` when nothing is due, `undefined` when the output is not that shape.
export function parseFreshDue(stdout: string): FreshDue | null | undefined {
  let data: unknown
  try {
    data = JSON.parse(stdout)
  } catch {
    return undefined
  }
  if (!data || typeof data !== 'object' || !('due' in data)) return undefined
  const due = (data as { due: unknown }).due
  if (due === null) return null
  if (!due || typeof due !== 'object') return undefined
  const d = due as Record<string, unknown>
  if (typeof d.key !== 'string' || !d.key || typeof d.task !== 'string' || !FRESH_BOUNDARIES.includes(d.boundary as string)) return undefined
  const out: FreshDue = {
    key: d.key, task: d.task, boundary: d.boundary as FreshBoundary,
    milestone: typeof d.milestone === 'number' || typeof d.milestone === 'string' ? d.milestone : null,
    at: typeof d.at === 'string' ? d.at : '', told: d.told === true,
  }
  if (d.decision !== undefined && d.decision !== null) {
    const decision = parseDecision(d.decision)
    if (decision) out.decision = decision
    else out.badDecision = true
  }
  return out
}

// The session's marker file, where orch keeps it (sessions.store_dir in orchlib: ORCH_DATA's `sessions`, else under ORCH_DIR alone
// `<ORCH_DIR>/.sessions`, else `~/.claude/orch-data/sessions`), so a pane start can tell an orch session without running orch (D10).
export function freshDueFile(o: { home: string; data?: string | null; dir?: string | null; sid: string }): string {
  const store = o.data ? `${o.data}/sessions` : o.dir ? `${o.dir}/.sessions` : `${o.home}/.claude/orch-data/sessions`
  return `${store.replace(/\\/g, '/')}/fresh-due/${o.sid}.json`
}

// The wake after a boundary's fresh start: the task's resume, except after a task ended (nothing is left to do: no wake, D7).
export const boundaryWake = (due: FreshDue): string | null => (due.boundary === 'ended' ? null : FRESH_WAKE_TEXT(due.task))
// The wakes for an agent that was told to end its turn (`told`) when the pane then starts nothing: the session was small, or the
// user was offered the fresh start instead (the setting, no terminal, a refused swap).
export const BOUNDARY_CARRY_ON = (tokens: number) => `orch-pane: no fresh start was needed (${Math.round(tokens / 1000)}K tokens); carry on`
export const BOUNDARY_NOT_NOW = (why: string) => `orch-pane: no fresh start now (${why}); carry on`

const TASK_OVER = ['done', 'abandoned', 'merged']
// The task this session drives (`this_session`, from `orch status --json --session`): exactly one that is not over, else null.
export function freshTaskOf(tasks: readonly StatusTask[]): StatusTask | null {
  const mine = tasks.filter(t => t.this_session === true && !TASK_OVER.includes(t.state))
  return mine.length === 1 ? mine[0]! : null
}

// D5's once-per-step key: the current step(s), else the state and how many steps are done.
export function freshStepKey(t: StatusTask): string {
  const cur = t.steps.current?.filter(Boolean) ?? []
  return `fresh:${t.id}:${cur.length > 0 ? cur.join('+') : `${t.state}-${t.steps.done ?? 0}`}`
}

// The session ids a fresh start replaced, newest last, as `$.store` keeps them; anything else stored reads as none.
export const FRESH_REPLACED_MAX = 50
export const replacedList = (stored: unknown): string[] => (Array.isArray(stored) ? stored.filter((x): x is string => typeof x === 'string') : [])
export const withReplaced = (stored: unknown, id: string) => [...replacedList(stored).filter(x => x !== id), id].slice(-FRESH_REPLACED_MAX)

// One text cut to `max` characters, the cut marked.
export const cutText = (text: string, max = FRESH_CUT) => text.length <= max ? text : `${text.slice(0, max - 1)}…`

// The user's own last messages: user rows with text (a tool result's row has none), newest last; not orch's own notes and wakes,
// nor any prompt a plugin submitted (the transcript keeps those as "The <plugin> plugin sent a message:" then the text; probed).
export function lastUserTexts(rows: readonly { role: string; text?: unknown }[], keep = FRESH_KEEP): string[] {
  const ours = (t: string) => t.startsWith(FRESH_SEED_START) || t.startsWith('orch-pane: ') || /^The \S+ plugin sent a message:/.test(t)
  return rows
    .filter(r => r.role === 'user' && typeof r.text === 'string')
    .map(r => (r.text as string).trim())
    .filter(t => t !== '' && !ours(t))
    .slice(-keep)
    .map(t => cutText(t))
}

// Why the previous conversation was left, in the note's parenthesis.
const FRESH_WHY: Record<FreshReason, string> = { resume: 'cache expired', checkpoint: 'left at a checkpoint', adhoc: 'left at your request', boundary: 'left at a task boundary' }

// The seed row's text (D2, revisions 1 and 2). `ended`: the task is over (a task-end boundary): no resume, its digest is its retro.md.
export function seedText(a: { oldId: string; tokens: number; reason: FreshReason; task: string | null; last: readonly string[]; ended?: boolean; since?: readonly string[] }): string {
  const parts = [
    `${FRESH_SEED_START}: the previous one (session ${a.oldId}, ${Math.round(a.tokens / 1000)}K tokens, ${FRESH_WHY[a.reason]}) is kept; \`/resume ${a.oldId}\` returns to it.`,
  ]
  if (a.task && a.ended) parts.push(`The task ${a.task} ended: nothing of it is left to do; its digest is in its retro.md, in the task's folder.`)
  else if (a.task) parts.push(`First run \`orch resume ${a.task}\` and continue from its packet.`)
  else parts.push(`Run \`orch resume --session ${a.oldId}\` for where it stood (folder, changes, the last reply).`)
  // D5: a clear-cold carried out on the user's prompt quotes what the user said after the agent decided it (the talk the task files
  // may not hold); the held prompt itself follows as the next message.
  if (a.task && a.since && a.since.length > 0) {
    parts.push([
      'Your messages since orch decided to start this conversation fresh, carried over by orch for context only: they were already handled in the previous conversation; do not act on them again unless the user asks.',
      ...a.since.map((t, i) => `--- ${i + 1} of ${a.since!.length} ---\n${t}`),
    ].join('\n\n'))
  }
  // Revision 2 (user, Q7): a fresh start in a task (resume, checkpoint) carries no messages, the task's files say the rest; one
  // without a task (the button, or a resume) carries them.
  if (!a.task && a.last.length > 0) {
    parts.push([
      'Your last messages there, carried over by orch for context only: they were already handled in the previous conversation; do not act on them again unless the user asks.',
      ...a.last.map((t, i) => `--- ${i + 1} of ${a.last.length} ---\n${t}`),
    ].join('\n\n'))
  }
  return parts.join('\n\n')
}

// -- clear-cold on the user's next prompt (D3, D5, D8) --

// What the user sees in place of the held prompt, while orch starts the session fresh and sends it on.
export const HOLD_TEXT = (task: string) => `orch is starting this session fresh (cache expired, decision of ${task}); your prompt follows`

// D8: a typed prompt that is never held. A slash command, a prompt the person does not see as typed, attachments (a plugin's
// re-submit carries none), an `@` mention (not expanded for a plugin's prompt), one typed over a running turn, or anything not the
// person's own Enter at the terminal.
export function holdPassThrough(e: { text: string; command?: unknown; isMeta?: boolean; attachments?: readonly unknown[]; turnId?: string; origin?: { kind: string } }): boolean {
  return e.command !== undefined || e.isMeta === true || (e.attachments?.length ?? 0) > 0 || e.turnId !== undefined
    || e.origin?.kind !== 'composer' || /(^|\s)@\S/.test(e.text)
}

// The time (ms) of each `user` or `assistant` row with a `uuid` in a piece of transcript (JSON lines), by uuid. `whole` as for
// `lastTalkAt`: else the first, maybe cut, line is skipped.
export function rowTimes(text: string, whole: boolean): Map<string, number> {
  const out = new Map<string, number>()
  const lines = text.split('\n')
  for (let i = whole ? 0 : 1; i < lines.length; i++) {
    const line = lines[i]!.trim()
    if (!line) continue
    let row: unknown
    try {
      row = JSON.parse(line)
    } catch {
      continue
    }
    if (!row || typeof row !== 'object') continue
    const { type, timestamp, uuid } = row as { type?: unknown; timestamp?: unknown; uuid?: unknown }
    if ((type !== 'user' && type !== 'assistant') || typeof timestamp !== 'string' || typeof uuid !== 'string') continue
    const at = Date.parse(timestamp)
    if (Number.isFinite(at)) out.set(uuid, at)
  }
  return out
}

// D5: the messages after `from` (ms): those after the last row stamped at or before it; when every stamped row is later (the
// decision is older than the transcript read), those from the first stamped one; none when no row's uuid has a stamp.
export function rowsAfter<R extends { uuid?: string }>(rows: readonly R[], times: ReadonlyMap<string, number>, from: number): R[] {
  let lastBefore = -1
  let firstAfter = -1
  rows.forEach((r, i) => {
    const at = r.uuid === undefined ? undefined : times.get(r.uuid)
    if (at === undefined) return
    if (at <= from) lastBefore = i
    else if (firstAfter < 0) firstAfter = i
  })
  if (lastBefore >= 0) return rows.slice(lastBefore + 1)
  return firstAfter >= 0 ? rows.slice(firstAfter) : []
}

// The time (ms) of the last `user` or `assistant` row in a piece of transcript (JSON lines); null when there is none. `whole`: the
// text starts at the file's start, so its first line is whole; else the first line may be cut and is skipped. Bookkeeping rows
// (last-prompt, cost-state, summary, …) and lines that do not parse are passed over.
export function lastTalkAt(text: string, whole: boolean): number | null {
  const lines = text.split('\n')
  for (let i = lines.length - 1; i >= (whole ? 0 : 1); i--) {
    const line = lines[i]!.trim()
    if (!line) continue
    let row: unknown
    try {
      row = JSON.parse(line)
    } catch {
      continue
    }
    if (!row || typeof row !== 'object') continue
    const { type, timestamp } = row as { type?: unknown; timestamp?: unknown }
    if (type !== 'user' && type !== 'assistant' || typeof timestamp !== 'string') continue
    const at = Date.parse(timestamp)
    if (Number.isFinite(at)) return at
  }
  return null
}
