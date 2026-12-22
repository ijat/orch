// The plugin's types contract (one self-contained file): orch-pane's types, then orch-ui's, then the state of both
// mods under the plugin's one name (their keys do not overlap).

// ---- orch-pane

// The part of `orch status --json` (schema 1) this mod reads. Missing data is null.
export type StatusRole = {
  role: string | null
  state: string | null
  step: string | null
  note: string | null
  pct?: number | null
}

export type StatusSpawn = {
  ts: string | null
  role: string | null
  agent: string | null
  tier: string | null
  steps: string[] | null
  milestone: number | null
  returned: boolean
}

export type StatusStep = { id: string; title: string | null; done: boolean; current: boolean; summary: string | null }

export type StatusMilestone = {
  n: number
  goal: string | null
  size: string | null
  state: 'done' | 'current' | 'pending'
  summary: string | null
}

// One parked question of `orch status --json`. An orch from before the questions block has none of this.
export type StatusOption = { label: string; text: string | null; kind: string | null; recommended: boolean }

// One condition of a dependent question: it holds when the parent's answer is one of these labels (all conditions must).
export type ShowIf = { id: string; any: string[] }
// A replaced answer, oldest first in the list; `void` says why a later answer took it back.
export type OldAnswer = { answer: string; at: string | null; until: string | null; via: string | null; void: string | null }
export type Visibility = 'shown' | 'hidden' | 'not_needed'

export type StatusQuestion = {
  id: string
  n: number
  status: string
  text: string
  topic: string | null
  group: string | null
  reversible: string | null
  // Several options may be picked; the answer is the chosen labels joined by `|`. Absent in an orch from before multi-select.
  multi?: boolean
  blocks: string | null
  asked_by: string | null
  asked: string | null
  options: StatusOption[]
  answer: string | null
  answered: string | null
  // `full`, or `compact` / `minimal` once the list's byte budget is spent: those two carry no options. An answered
  // question past the newest few of the history is `history`: no options, but its answer, time and topic.
  detail?: 'full' | 'compact' | 'minimal' | 'history'
  // Absent in an orch from before dependent and changeable questions: such a question is shown, never changed.
  show_if?: ShowIf[]
  visibility?: Visibility
  old_answers?: OldAnswer[]
  changed?: string | null
}

// `open` counts the shown open questions; `waiting` and `not_needed` split off it (absent in an older orch).
export type QuestionCounts = { open: number; answered: number; assumed: number; withdrawn: number; waiting?: number; not_needed?: number }

export type StatusQuestions = {
  counts: QuestionCounts
  groups: { group: string | null; label: string; counts: QuestionCounts }[]
  open_group: string | null
  open: StatusQuestion[]
  history: StatusQuestion[]
  history_total: number
  // Only with `--question-ids`: the named questions, any status, in full.
  extra?: StatusQuestion[]
}

export type StatusTask = {
  id: string
  repo: string | null
  slug: string | null
  task_dir: string | null
  repo_path: string | null
  worktree: string | null
  in_cwd: boolean | null
  // Absent on an orch older than `--session`; null when the pane passed no session id.
  this_session?: boolean | null
  // Absent on an orch older than project agents; the driving session's UUID (lowercase) when the task has one, else null.
  driver?: string | null
  // Whether that session is live in Claude Code's registry: null with no driver or an unknown registry; absent on an older orch.
  driver_live?: boolean | null
  state: string
  state_words: string | null
  mode: string | null
  shape: string | null
  program: boolean | null
  milestone: string | null
  milestone_no: number | null
  summary: string | null
  updated: string | null
  last_log: string | null
  questions_open: number | null
  // Absent on an orch older than the questions block.
  questions?: StatusQuestions | null
  running: { roles: StatusRole[]; last_spawn: StatusSpawn | null; spawns?: StatusSpawn[] }
  steps: {
    total: number | null
    done: number | null
    percent: number | null
    current: string[] | null
    items: StatusStep[]
    // True when the plan has no real step yet (the template's `<title>` step does not count); absent otherwise.
    drafting?: boolean
  }
  milestones: { done: number; total: number | null; items: StatusMilestone[] } | null
  overall: { percent: number | null; estimate: boolean; basis: string }
  error: string | null
}

// A terminal Claude Code session that drives no orch task (the session store; `orch status --json`). Absent on an orch
// older than session tracking. `this_session` is null when the pane passed no session id.
export type StatusSession = {
  id: string
  title: string | null
  first_prompt: string | null
  last_prompt: string | null
  cwd: string | null
  repo: string | null
  live: boolean
  ended: string | null
  started: string | null
  last_active: string | null
  in_cwd: boolean | null
  this_session: boolean | null
}

export type StatusJson = { schema: 1; generated: string; cwd: string | null; tasks: StatusTask[]; sessions?: StatusSession[] }

// The part of `orch-index status --json` (schema 1) this mod reads. Missing data is null or absent.
export type IndexStatus = {
  schema: 1
  state: 'none' | 'current' | 'stale' | 'outdated'
  indexing: boolean
  indexed_commit: string | null
  head_commit: string | null
  commits_behind: number | null
  indexed_at: string | null
  db_bytes: number | null
  counts: { files: number; symbols: number; refs: number; includes: number; bases: number; names: number } | null
  parse_error_files: number | null
  parse_error_structural: number | null
  extractor_version?: string | null
  binary_extractor_version?: string | null
  languages?: Record<string, number>
  last_index?: {
    kind: string
    seconds: number
    files_total?: number
    extracted: number
    reused?: number
    files_per_sec?: number
  } | null
  history?: { at: string; kind: string; seconds: number; extracted: number }[]
  usage?: {
    window_days: number
    queries: number
    by_command: Record<string, { n: number; p50_ms: number; p95_ms: number }> | null
    zero_hit_pct: number
    stale_answer_pct: number
    // null until a query carries a trust label (orch-index reports it so after a fresh index).
    label_mix: Record<string, number> | null
    last_query_at: string | null
  } | null
}

// okAt: when the last good fetch landed (an error keeps it). index: the code index of the session folder;
// indexNote says why there is none (orch-index missing, or it failed).
export type Snapshot = {
  data: StatusJson | null
  error: string | null
  fetchedAt: number | null
  okAt: number | null
  index: IndexStatus | null
  indexNote: string | null
  about?: About | null
}

// One installed part: version and commit, or `installed: false`. commit is null when the part does not record one.
export type AboutPart = { name: string; installed: boolean; version: string | null; commit: string | null }
export type About = AboutPart[]

// `orch doctor --json` (schema 1): one entry per check; `fixed` is there after `--fix`.
export type DoctorCheck = {
  id: string
  area: 'index' | 'install' | 'settings' | 'tasks'
  status: 'ok' | 'warn' | 'fail'
  title: string
  detail: string
  fix: { kind: 'auto' | 'manual' | 'none'; text: string }
}
export type DoctorFixed = { id: string; result: 'done' | 'failed' | 'skipped'; detail: string }
export type DoctorReport = {
  schema: 1
  repo: string | null
  checks: DoctorCheck[]
  counts: { ok: number; warn: number; fail: number }
  fixed?: DoctorFixed[]
}
// The Doctor section's one state: nothing run yet, running (a second press does nothing), a report, or why it could not run.
export type DoctorState =
  | { state: 'idle' }
  | { state: 'running'; fix: boolean }
  | { state: 'done'; report: DoctorReport }
  | { state: 'error'; message: string }

// A plain-language summary, by the cache key of the text it summarises.
export type PlainEntry = { state: 'pending'; at: number } | { state: 'done'; text: string } | { state: 'error'; reason: string }

// The Ask box's one question and its answer.
export type AskState =
  | { state: 'idle' }
  | { state: 'busy'; question: string; at: number }
  | { state: 'done'; question: string; answer: string }
  | { state: 'error'; question: string; reason: string }

// The folded bottom panel's open tab; null is all folded.
export type Tab = 'history' | 'ask' | 'more'

// An unsent answer, per task and question id (kept in $.store, D5). `answer` is what Next recorded: the option's
// label or the typed text. Only a confirmed draft is sent.
export type Draft = {
  pick: string | null
  custom: string | null
  confirmed: boolean
  skipped: boolean
  group: string | null
  answer: string | null
}
export type Drafts = Record<string, Record<string, Draft>>

// What a person picked in the change view of a sent question: not a draft, it is sent only by `Change answer`.
export type ChangeDraft = { pick: string | null; custom: string | null }

// What the answering panel remembers between draws: the question in view and the open group of each task, other
// groups' questions fetched on demand, and what a Send or a change said.
export type QState = {
  current: Record<string, string | null>
  group: Record<string, string | null>
  fetched: Record<string, StatusQuestion[]>
  // Full entries (options and all) fetched with `--question-skip` (an open question the status block drew without them)
  // or `--question-ids` (a sent one).
  full: Record<string, StatusQuestion>
  // The sent question the person went to (a sent one is in view only while it is this one), and the one opened from
  // History, which stays in the list whatever its age.
  viewing: Record<string, string | null>
  pinned: Record<string, string | null>
  // Change-view picks, by task and question.
  changes: Record<string, ChangeDraft>
  sending: Record<string, boolean>
  error: Record<string, string | null>
  // Answers this session wrote, by task and question, until a status read that began after the write has landed: those
  // questions are closed whatever the last read says. '' for one orch refused as answered elsewhere.
  written: Record<string, Record<string, string>>
}

// ---- orch-pane: the Project agents card
// The shapes the card keeps in its state (PluginState below). hooks/pa/lib.ts parses the gate and the poll, hooks/pane/agents.ts
// the rest; both re-export these from here.

// `project-agents gate --json`. `detail`: the gate's own words for why it is off (null when it gave none); `setting`: the stored
// setting before the terminal rule (null when it is not one of the three values).
export type Gate = {
  on: boolean; value: 'auto' | 'offer' | 'off'; why: 'setting' | 'no-terminal' | null
  detail: string | null; setting: 'auto' | 'offer' | 'off' | null
}
// `project-agents poll --json`.
// `at` (null when the message has none) with `seq` and `fromSession` is the message's identity (hooks/pa/lib.ts `messageId`): a seq alone is not one.
export type PollMessage = { seq: number; at: string | null; kind: string; text: string; fromSession: string; fromAgent: string | null; fromName: string }
// `kind` and `at` are as the notice file has them ('' and null when it has none).
export type PollNotice = { seq: number; name: string; text: string; kind: string; at: string | null }
export type PollHeld = { seq: number; at: string | null; fromSession: string; name: string; reason: string }
// The polling session's own record (D6), registry facts only; null when no record names this session.
export type Owner = { sessionId: string; agentId: string | null }
export type Self = {
  id: string; state: string; origin: 'opened' | 'adopted'; task: boolean; busy: boolean; served: boolean
  class: 'prompting' | 'bypassing' | null // the session's own permission class (null: not known to orch yet)
  owners: Owner[]
}
// `mode`: the session's mode as orch has it on file, read once with the judgement (null: unknown or absent).
export type Poll = { message: PollMessage | null; notices: PollNotice[]; held: PollHeld[]; self: Self | null; mode: string | null }

// `project-agents list --json`.
export type PaOwner = { sessionId: string; agentId: string | null }
export type PaQuestion = { kind: string; text: string }
export type PaAgent = {
  id: string; sessionId: string; task: string; name: string; origin: 'opened' | 'adopted'; repoRoot: string
  root: { sessionId: string; repoRoot: string } | null
  owners: PaOwner[]; state: string; stateAt: string | null; servedAt: string | null
  background: boolean // its own session has background work in flight (D21): an idle agent with it counts as busy to its owners
  question: PaQuestion | null; closedReason: string | null
  byOrch: boolean // the terminal's tab was opened by orch (counts toward the cap)
  shown: string; twin: boolean; live: boolean | null; closeBlocked: string | null
}
export type PaUnmanaged = { sessionId: string; name: string; cwd: string; adoptable: boolean }
export type PaList = { agents: PaAgent[]; sessions: string; unmanaged: PaUnmanaged[] | null; unreadable: number }

// `project-agents check list --json`: one clash check.
export type CheckState = 'open' | 'clear' | 'clash'
export type CheckParty = { kind: string; id: string; name: string; why: string; ask: string | null }
export type PaCheck = {
  id: string; by: string; repo: string; action: string; target: string
  asked: { sessionId: string; reply: string | null }[]
  affected: CheckParty[]; blockers: CheckParty[]; unknown: { kind: string; id: string; why: string }[]
  state: CheckState; created: string; decidedAt: string | null; overriddenAt: string | null; overriddenBy: string | null
}

// The card's three reads: the last good answer of each (null until one was read) and the last error of each.
export type PaData = {
  list: PaList | null; poll: Poll | null; checks: PaCheck[] | null
  errors: { list: string | null; poll: string | null; checks: string | null }
}

// The three settings (null until a read gave a value).
export type PaSettings = { mode: 'auto' | 'offer' | 'off' | null; max: number | null; idleMin: number | null }
export type SettingName = 'project_agents' | 'project_agents_max' | 'project_agent_idle_min'

// The More tab's Session section: the ten settings (the value of each, null until a read gave one: a word, or a threshold in
// thousands of tokens), and why a fresh start happens (resume, a checkpoint, the no-task button, or a task boundary orch marked).
export type FreshName = 'fresh_resume' | 'fresh_checkpoint' | 'fresh_adhoc' | 'fresh_threshold_k' | 'fresh_boundary' | 'fresh_boundary_k' | 'instructions' | 'session_tracking' | 'outline_reads' | 'compact_grep'
export type FreshSettings = Record<FreshName, string | number | null>
export type FreshReason = 'resume' | 'checkpoint' | 'adhoc' | 'boundary'

// The one action in flight: the verb a press runs (without its `--check`), and the route through a clash check it may take.
export type CheckTarget = { action: 'stop' | 'adopt' | 'forget' | 'merge' | 'push'; flag: '--agent' | '--session' | '--branch'; value: string }
export type VerbSpec =
  | { v: 'focus' | 'release'; id: string }
  | { v: 'close'; id: string; force: boolean }
  | { v: 'adopt'; sessionId: string; task: string | null }
  | { v: 'open'; path: string; task: string | null; fresh: boolean }
export type PaPhase = 'running' | 'confirm' | 'waiting' | 'clash' | 'unmanaged'
// Plain data (it is kept in an atom for the drawing); `checkId` is set once a check was asked.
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
// The line a finished action leaves under its row.
export type PaResult = { key: string; line: string; tone: 'error' | 'warning' }

// ---- orch-ui

// The reply formatter's rewrite as parts (hooks/format.ts parses it), which route took the reply, and the
// per-message entry (by the key of the reply's text), the keys that received a valid
// entry in turn order, and this session's counts with the last outcome.
export type RouteKind = 'short' | 'long'
export type BannerTag = 'act' | 'ok' | 'info'
export type RowTag = 'error' | 'warn' | 'note' | 'good'
export type SectionTag = 'do' | 'more' | 'ask'
export type Row = { tag: RowTag; title: string; detail: string[] }
export type Part =
  | { kind: 'banner'; tag: BannerTag; title: string }
  | { kind: 'plain'; body: string }
  | { kind: 'section'; tag: SectionTag; title: string; body: string }
  | { kind: 'card'; title: string; rows: Row[] }
export type FmtEntry =
  // `since`: when the conversion was claimed (ms since the epoch), for the placeholder's elapsed seconds
  | { state: 'pending'; since?: number }
  | { state: 'done'; kind: RouteKind; parts: Part[] }
  | { state: 'kept'; kind: RouteKind; reason: string }
// The main loop's turns: the number of the newest turn that started, and when it started while it runs (null once it ended).
export type FmtTurn = { n: number; at: number | null }
// The placeholder's animation: the frame number and the time (ms since the epoch) of the last tick.
export type FmtFrame = { i: number; now: number }
export type FmtOrderItem = { key: string; seq: number }
export type FmtStats = {
  formatted: number
  kept: number
  last: { reason: string; kind: RouteKind; model: string } | null
  // money by the billing that paid: api runs and subscription (plan) runs are kept apart
  spentApiUsd: number
  spentPlanUsd: number
  // the last run's billing; labels a $0.00 note while nothing has been spent
  billing: Billing | null
  viaBaseUrl: boolean
  // eligible replies seen, how many carried the marker, and on-request conversions (the ones the user had to ask for)
  eligible: number
  marked: number
  asked: number
}
// Which replies are converted: only the ones the orchestrator marked, or every eligible one.
export type Trigger = 'marked' | 'auto'
// The newest eligible reply of the session by turn.complete order; `retried` once a request converted it a second time.
export type FmtLatest = { key: string; text: string; seq: number; retried: boolean }

// One formatter call through a `claude -p` child (hooks/format.ts builds the argv and env and checks the stream).
// `api` is `--bare` with ANTHROPIC_API_KEY; `subscription` is the claude.ai login with the key blanked.
export type Billing = 'api' | 'subscription'
export type Effort = 'low' | 'medium' | 'high'
// Where an api run gets its key: the session's ANTHROPIC_API_KEY (inherited, never read), or the key file.
export type KeySource = 'env' | 'file'
export type CallRequest = { system: string; prompt: string; model: string; effort: string; kind: RouteKind }
// Why a call produced no text. The first group stops formatting for the session until a row is pressed.
export type CallReason =
  | 'billing-mismatch'
  | 'model-mismatch'
  | 'no-credential'
  | 'auth-failed'
  | 'cli-missing'
  | 'cloud-provider'
  | 'base-url-set'
  | 'workdir-failed'
  | 'key-file-missing'
  | 'key-file-unsafe'
  | 'key-file-invalid'
  | 'rate-limited'
  | 'overloaded'
  | 'api-error'
  | 'truncated'
  | 'cli-error'
  | 'no-answer'
  | 'cli-output'
  | 'cli-failed'
  | 'timeout'
export type CallOutcome =
  | { ok: true; text: string; costUsd: number; durationMs: number; durationApiMs: number; outputTokens: number }
  // paidBy is set where the run's own report names who paid (billing-mismatch); otherwise the configured billing paid.
  | { ok: false; reason: CallReason; costUsd: number; paidBy?: Billing }

declare module 'claude-code' {
  interface PluginState {
    orch: {
      // orch-pane
      snapshot: Shaped<Snapshot>
      showAll: boolean
      expanded: Record<string, boolean>
      dismissed: boolean
      frame: number
      plain: Record<string, PlainEntry>
      ask: AskState
      tab: Tab | null
      ai: boolean
      notify: boolean
      compactSend: boolean
      auto: boolean
      // "Offer Mythos security reviews": the value `orch setting get mythos_review` printed (the CLI's file is the source)
      mythos: boolean
      // "Keep agent docs out of repos": the value `orch setting get agent_docs` printed, and the last line `orch docs enable|disable` printed
      agentDocs: boolean
      agentDocsNote: string
      // "Auto-memory off for this project": what `orch memory status --json` said (off = the project's local settings file says false)
      memory: { off: boolean; note: string | null }
      // The Doctor section: what `orch doctor` last gave (a report, or why it could not run); runs only on a press
      doctor: DoctorState
      drafts: Shaped<{ loaded: boolean; byTask: Drafts }>
      qstate: QState
      hist: { query: string; page: number }
      // The Project agents card: the gate (null until read, or when the read failed), the reads' answers, the three settings,
      // this session's repo root, the banner line, a More-tab setting press the CLI refused, the one action and its result line
      paGate: Shaped<Gate | null>
      paData: Shaped<PaData>
      paSettings: Shaped<PaSettings>
      paRepo: Shaped<string | null>
      paBanner: Shaped<string | null>
      paSettingError: Shaped<{ name: SettingName; line: string } | null>
      paAction: Shaped<PaAction | null>
      paResult: Shaped<PaResult | null>
      // The More tab's Session section (fresh start, instructions): the five values and a refused press's line; and the pane's
      // "Start fresh" offer (why and the size it was made at), null when there is none
      freshSettings: Shaped<FreshSettings>
      freshSettingError: Shaped<{ name: FreshName; line: string } | null>
      freshOffer: Shaped<{ reason: FreshReason; tokens: number; task: string | null } | null>
      // orch-ui
      fmtOn: boolean
      fmtPills: boolean
      fmtOrch: boolean
      fmtRaw: boolean
      fmtSeq: number
      fmtOrder: FmtOrderItem[]
      fmtStats: FmtStats
      fmtEntries: StateFamily<FmtEntry>
      fmtMarks: StateFamily<boolean>
      fmtModel: string
      fmtEffort: string
      fmtBilling: Billing
      fmtKey: KeySource
      fmtPause: string | null
      fmtTrigger: Trigger
      fmtLatest: FmtLatest | null
      fmtLoaded: boolean
      fmtTurn: FmtTurn
      fmtFrame: FmtFrame
      // conversions claimed and not yet ended; the animation timer runs while any is, or while a turn runs
      fmtPendingN: number
      fmtTicking: boolean
      // counts the changes to the originals of hidden replies (module state), so a row that read it draws again
      fmtHeld: number
    }
  }
}
