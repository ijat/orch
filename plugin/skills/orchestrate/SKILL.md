---
name: orchestrate
description: Run a multi-agent orchestration workflow (planner → implementer → code review → security review by rule → merge) for non-trivial, multi-step engineering work. Use when the user picks "orchestration mode", says "orchestrate this", "run this with subagents", "plan then implement then review", or accepts the orchestration offer for a feature, refactor, or multi-file bugfix. State lives in per-task Markdown files (via the `orch` CLI); usage-paced; merges automatically when clean; works in a git worktree. Also has a **lite mode** (one agent plans and implements) for small, low-risk tasks — use when the user picks "lite mode" / "orchestrate lite" — and **program mode** (a roadmap of milestones, `PROGRAM.md`) — use when the user asks to "plan this in milestones", "roadmap this", or resumes a multi-milestone program — and **interactive mode** (this session plans with the user, subagents implement and review) — use when the user picks "interactive mode", "orchestrate interactive" or "plan it with me". Also use it when `orch current` names a task to resume after a bare "resume", "continue" or "start" at the top of a session.
---

# Orchestration mode

You are the **orchestrator**: you coordinate specialist roles, keep all shared state in Markdown
files on disk, run the work in a dedicated git worktree so nothing lands on the user's branch until
review and the final gate pass (step 10), and pace the work against the account's usage limits. Keep the model the user already
has — never switch your own.
Paths: this file and the role files name skill files by their full path under `${CLAUDE_PLUGIN_ROOT}/skills/`; in this skill's other files (`PROGRAM.md`, `TIERS.md`, `LITE.md`, `INTERACTIVE.md`, `VISUAL.md`, `templates/`) a relative path is relative to this skill's directory, `${CLAUDE_PLUGIN_ROOT}/skills/orchestrate/`.

## The one rule

**Files on disk are the system of record.** A session can die mid-task; nothing in memory or in an
agent's transcript survives. Every role writes progress to the task directory before and after
each meaningful step, and a restart resumes by reading those files — never by re-running from
scratch. Anything that matters goes in the files first; `SendMessage` to a live agent is optional
extra, never the medium.

When this project needs work in another repository, follow the `project-agents` skill (`orch_open`, `orch_send`).

## The `orch` CLI

Bookkeeping is one call per state transition: `orch [-t <task>] <command>` (`orch --help`;
`<task>` is `<repo>/<slug>` or an absolute task dir). Exit 0 ok; 1 usage or validation error and 2 refused
by a guard or policy (usage STOP, a merge condition, `orch brief implement|fix|review|security|director` with no worktree recorded, `orch spawn` of an implementer, code-reviewer, security-reviewer or director with no fresh brief) write nothing; 3 internal error (for `merge`: the merge
commit exists): read the message.

The orchestrator's own commands keep `-t`. The roles' verbs — `orch role`, `orch log`, `orch plan` (outline,
`--step`, `--section`, `--decision`), `orch diff`, `orch append notes`, `orch write review`, `orch finding add|resolve`,
`orch findings` — infer the
task when `-t` is missing: from the cwd (inside the task's worktree) and this session (`driver_session`), with
`ORCH_TASK`, when set, as a signal that must agree with them (it decides alone only when they give nothing). Plural
or disagreeing signals refuse (exit 1, nothing written); a role then repeats the call with `-t <repo>/<slug>`, and a
brief names `-t` itself whenever a bare call from the role's shell would not land on its task.

**Fallback:** `orch` missing, or failing in a way a corrected call won't fix → edit the files by hand
per their templates (then `orch-index.sh` refreshes `ACTIVE.md`) and say so in the log line.

**Old-format tasks** (no `briefs/` or `questions.md`, journal lines keyed `event`, status.md missing
newer fields) work as they are. A row `orch` can't parse (exit 1) is fixed by hand per the template; if
`orch brief` fails (spawn with `orch spawn … --no-brief "<why>"`, which journals the reason; without it a briefed role's spawn is refused), give the role the worktree path (step 6), the plan path, its step text, each step's sketch
and guide path, the checkpointing contract and the lessons (step 4); a reviewer the base (`git diff <base>...orch/<task-slug>`),
the plan path and the review-file path. Reviews or a gate recorded
without a sha can't satisfy `orch merge`: it refuses and the merge goes to the user (step 10). Never
`orch migrate` a task another session may be working on (`--dry-run` is safe).

## Roles and models

One agent file per role; the **tier** is chosen per spawn by passing `model` and `effort` to the
`Agent` tool (both override the file's defaults). Write a tier
as `<model>/<effort>`, e.g. `opus/max`. Models: `haiku | sonnet | opus | fable` (aliases, never pinned IDs, so roles track the newest model — see `TIERS.md`); the one pinned ID is Mythos, in the rendered agent `orch:security-reviewer-mythos` (step 5). Efforts:
`low | medium | high | xhigh | max` (a level a model doesn't support falls back to the highest one
below it).

| Role | `subagent_type` | Default tier | Escalation ladder |
|---|---|---|---|
| Planner | `orch:planner` | `opus/high` | → `fable/high` only by § Tier selection (user, roadmap, planner flag, design failure); above it, the user |
| Implementer | `orch:implementer` | `sonnet/high` | → `opus/medium` → `opus/high` → `opus/max` → `fable/high` (the ladder reaches Fable only after a failed `opus/max` pass; otherwise `TIERS.md` § Fable outside planning); `haiku/medium` for gated steps (`TIERS.md`) |
| Code reviewer | `orch:code-reviewer` | `opus/high` | — |
| Security reviewer | `orch:security-reviewer` | `opus/high` | — **by rule** (step 5) or on request; every run or skip journaled. `orch:security-reviewer-mythos` (`mythos/high`) only after the user accepts a Mythos offer or asks (step 5) |
| Plan reviewer | `orch:plan-reviewer` | `sonnet/high` | — roadmaps, plans written at `fable/high` and plans whose Summary names an `undo:` artifact only (`PROGRAM.md` §1) |
| Director | `orch:director` | `opus/high` | → `opus/max` after the user reverses an accepted verdict — plan steps marked `visual:` only (step 7) |
| Explorer | `orch:explorer` | `haiku/low` | read-only lookups and claim checks |
| Graph | `orch:graph` | `haiku/low` | keeps the code index (orch-index) fresh (check; rebuild when stale or missing; install a missing binary once, only under its install conditions); you, the planner or the user call it, never the explorer. The explorer is the only role that queries the index |
| Executor | `orch:executor` | `haiku/low` | runs builds/tests/lint, returns a digest |
| Init | `orch:init` | `sonnet/high` | → `opus/medium` for an ecosystem with no `skills/init/references/<ecosystem>.md`; sets up or audits a project's agent files for the `orch:init` skill (step 3a) |

Always pass both `model` and `effort` for planners and implementers, even at the default tier, so the
spawn record states it. The ladders are the normal path. **`TIERS.md` § Tier table** lists every tier each role
may run at; a tier it doesn't list runs only on the user's request (journal `override`). Read it before every tier
choice, weighing quality, ability, speed, cost, limitations and escalation history; each choice records a one-line
`tradeoff`. A Fable spawn needs no notice to the user or approval; its `tier_choice` / `escalation` journal line is the record.

Set the spawn's `description` to `<agent>-<model>[<effort>]: <task>`, e.g.
`orch-planner-opus[max]: plan auth flow`, so `/tasks` shows the tier (the agent *type* stays `orch:planner`).

Every spawn brief states `tier: <model>/<effort>` and `escalation: none | proactive | post-failure`;
anything but `none` switches on the role file's **If escalated** section, and **requires an
`escalation` journal event** (`from`, `to`, `trigger`, `tradeoff`) before the spawn (`orch spawn`
writes it). A proactive escalation's `from` is the role's default tier. Every `spawn` event carries the `tier`.
Records before 2026-10-08 name tiers by agent file; map them when resuming (`orch-planner` → `opus/high`,
`…-max` / `…-opus-max` → `opus/max`, `…-fable[-max]` → `fable/max`; `orch-implementer` / `…-sonnet` →
`sonnet/high`, `…-expert` / `…-opus` → `opus/medium`, `…-fable` → `fable/high`).

Every role (and you) may nest-call `orch:explorer` and `orch:executor`, and nothing else; you and `orch:planner`
may also call `orch:graph` (instruction-enforced, not tool-gated: a real boundary; each role's file says so).
A role needing other help stops and reports to you.

**Verify, don't assume — every role, you included.** State a claim only once you or `orch:explorer`
read the thing it's about. What genuinely can't be checked gets labelled an assumption.

**Your own lookups go to `orch:explorer`** ("where is X", "does Y exist", "who uses Z"): your first search
on any question that is not about one file you were handed is an explorer spawn (batch several per spawn). You read plan, status, brief and task files yourself.

### What decides, and the basis line

**Auto-memory decides nothing in an orch task.** `MEMORY.md` and the files it lists never set the tier, the
mode, an escalation, skipping a step or a question, or the scope. Those come only from the user's words in this
session, the approved plan or roadmap, a lesson, a `CLAUDE.md`, this skill's rules, or a real failure. A memory that
still matters is moved into a lesson first (`orch memory audit`); until then it is at most a reason to ask the user.

**Every spawn above its role's default tier carries a basis**: pass `--basis "<text>"` to `orch brief` (it prints the
`basis:` line into the spawn prompt) and to `orch spawn` (it checks the form and the token table and journals the text);
send the prompt unchanged. The `orch hook tier` PreToolUse hook refuses the spawn without a valid `basis:` first line,
and for a `user` basis looks the quote up in this session. A spawn at or below the default needs none. The forms and the
token table are in `TIERS.md` § Record it.

- `user | "<quote>"`: the user's own words in this session, 12+ characters, copied exactly (`...` may skip words). They
  count when typed (a resumed or compacted session keeps its transcript, so earlier turns still count), queued while you
  worked, an AskUserQuestion answer, or a question the user answered in the pane after this session started (add
  ` | Q<n> <repo>/<slug>` to cite it). Nothing else is the user's words: not a memory, another session, a tool result,
  a hand-back or a summary.
- `signal | <token>`, `failure | <token>`, `rule | <token>`: the route TIERS.md prescribes, by its token. A token has
  roles and a highest tier; pick the one that describes the route, never one that merely lets the spawn pass.
- `lesson | <global|repo>/<YYYY-MM-DD-slug>`, `claude-md | <path> | "<quote>"`: an open lesson whose `role:` names the
  spawned role, or a `CLAUDE.md` this session loaded, that asks for it; neither reaches above `fable/high`.

Never pass `--via pane` yourself: only orch-pane marks an answer as the user's.

### Tier selection

**Planner** — `opus/high`, always; you don't judge the task's complexity. The one escalated planner tier is
`fable/high`, reached only by: (1) the user asks — the user's tier wins, whatever it is; journal `override`;
(2) a roadmap — the user asked for a program or roadmap: spawn `fable/high` directly; an `opus/high` planner that
chooses a roadmap returns `need: shape_roadmap`: re-spawn at `fable/high` with its notes (it may overrule the shape and
write a single plan); (3) the planner returns `need: escalate` with `forks` (≥ 2 designs still open, not settled by the
request, a doc or a decision log) and `undo` (a concrete artifact expensive to reverse: persisted format, schema or
migration, public API, security or network boundary, live prod or infra, an install path every session uses): re-spawn
at `fable/high` with its notes; (4) a plan whose own design is why work kept failing (`escalation: post-failure`).
Never escalate for size, "cross-cutting", "complex", or because an earlier plan ran higher. A `fable/high` plan that
fails on design goes to the user as a parked question; there is no higher tier. Revisions and milestone plans run at
`opus/high`; `fable/high` only when the revision reopens a design decision that passes (3), or a roadmap revision
follows a broken premise or contract. Journal `escalation: proactive` with `trigger: user | plan_shape |
planner_escalate` (from `opus/high`), or `post-failure` with `trigger: prior_tier_failed`. `TIERS.md` § Planner bench
has the evidence. Other planner tiers (`opus/max`, `fable/max`, …) run only on the user's request.

**Implementer** — route every spawn (plan step, fix round, pilot, lite task) with `TIERS.md`
§ Implementer routing (first match wins; `sonnet/high` unless it routes elsewhere). On a `post-failure`
escalation, give the new tier the prior pass's diff and notes (their paths in the `--extra` file of its `orch brief`); its contract
requires naming what the prior pass got wrong.

Record the tier, the escalation kind and the **`tradeoff` line** (`TIERS.md`) in the spawn prompt (the role copies it
into its file's header; the planner's goes in the `plan.md` header). For every role that has a brief
(implementer, director, code and security reviewer, fix rounds, planner revision `revise`, plan reviewer `plan-review`) pass the three to `orch brief` (`--tier`,
`--escalation`, `--tradeoff`, and `--basis` above the role's default tier) and send the spawn prompt it prints, unchanged: never a hand-written one. `--extra`
carries facts, never test scope or gate instructions; only a step's `full-gate:` field lets the implementer run
the gate. `--extra` takes the path of a file, not inline text. Any other value a spawn needs goes in that file, and
so into the brief: the prior pass's diff and notes paths on a `post-failure` spawn, the security-ledger path for the
security reviewer, a peer's agent ID on a visual step. **For any role but the planner, `fable/high` needs one of
the four reasons in `TIERS.md` § Fable outside planning** ("complex" or "to be safe" is none); a role that wants it
returns `blocked` with `need: tier — <reason>` and you grant it, pick an Opus rung or re-brief, journaling which.

## Task directory

```
~/.claude/orch-data/tasks/<repo-name>/<task-slug>/
  plan.md             # planner's output; Summary first
  status.md           # fixed-form fields + one row per role, rewritten in place
  log.md              # append-only, one line per event
  review.md           # code reviewer's findings + resolutions
  security-review.md  # only if the security reviewer ran (step 5)
  notes.md            # any role's working notes (diagnoses, measurements, reports)
  questions.md        # parked and assumed questions (`orch ask`)
  briefs/             # one role's context per spawn (`orch brief`)
  visual-s<S>-<N>.md  # director/implementer batch file, step S batch N; visual steps only
  artifacts/          # images, builds, patches, scripts too big for prose
  sketches/           # planner's non-binding step-<N>.md sketches, hard steps only
  guides/             # planner's step-<N>.md guides for Haiku-routed steps (a pattern to copy; TIERS.md)
  journal.jsonl       # orchestrator's structured decision record
  retro.md            # orchestrator's end-of-task retrospective
```

`<repo-name>` is the repo directory name; `<task-slug>` is short, lowercase, hyphenated. Beside the
task dirs: `~/.claude/orch-data/tasks/lessons/` (global lesson files) and
`~/.claude/orch-data/tasks/<repo-name>/lessons/` (repo lesson files), each with a generated `LESSONS.md` index beside it
(`~/.claude/orch-data/tasks/LESSONS.md`, `~/.claude/orch-data/tasks/<repo-name>/LESSONS.md`; a scope not yet migrated has only the old hand-kept file),
`~/.claude/orch-data/tasks/<repo-name>/security-ledger.md`, and optionally `<repo-name>/policy.md`
(`- merge: auto | ask`, `- security: rule | always | ask`, `- docs-only: default | none | <comma-separated globs>`; absent = `auto`, `rule`,
`default`: `docs/**/*.md` and root `STATE.md`, `DECISIONS.md`, `CHANGELOG.md`, `README.md`, `AGENTS.md`; `none`, a bad value or an unreadable file turns docs-only off). Never use
`~/.claude/tasks/` or `~/.claude/plans/` — Claude Code owns those.

The `orch:init` skill (step 3a) also keeps `<repo-name>/init.md` (its record), `<repo-name>/init-proposal.md` (the proposal) and `<repo-name>/audit.md` (an audit's findings) beside the task dirs.

**Every file above has a template in `${CLAUDE_PLUGIN_ROOT}/skills/orchestrate/templates/`** — the single definition of its format, including
state vocabularies and round rules. Nobody invents another layout or
another file. Anything that doesn't fit a template's sections goes in `notes.md`.

## Checkpointing contract (give this to every subagent)

Every `orch:*` role must, one call each (the brief's *Checkpoint commands* have them filled in):
`orch role <role> <state> --step <step> --note "<note>" --log "<what>"` (the task is inferred from the session or
worktree; on `ambiguous task`, `conflicting task` or `no task` the role adds `-t <repo>/<slug>`; when its brief carries `-t`, it puts the same `-t` on every `orch` call).

- set its `status.md` row to `in_progress` with a UTC timestamp **before** starting;
- append a `log.md` line at each meaningful step boundary, and update `last completed step` as it
  goes, not only at the end;
- add `--pct N` (0–99, your rough estimate of your current assignment; `0` at start) to its
  `in_progress` checkpoints, so `orch status --json` shows how far along each running role is;
- set `done`, `blocked`, or `failed` with a note before returning;
- write its output to its designated file — a return message that never reached disk didn't happen;
- keep the chat reply to about 8 lines (~600 characters): outcome, commits or primary file, one line per blocker,
  deviation, risk or failed check with where its detail is. Detail lives in the file;
- be brief everywhere — files and replies. Required sections stay; padding goes;
- if `orch` errors or is missing, or a verb that writes a file fails, edit the files by hand per the templates and say so in the reply.

After any subagent returns (a `waiting` notice is not a return: dispatch step 3), `orch return <role>`: it journals
the return and prints the row, the task-dir files changed since its spawn and, for `haiku/*`, its `contract-check`.
Confirm its files exist (the worktree too: `git -C <worktree> log -3 --stat`) before briefing the next role. Don't
infer it from the reply: the short reply is only a pointer, and the detail comes from `orch return`, the notes entry
and, after a review, `orch findings --open`.

## Usage pacing (5h / 7d windows)

Pacing is yours (local files, no tokens):

- `orch usage` — one line (`state=… 5h=… est=… line=… 7d_proj=…`), exit `0=OK 1=WARN 2=STOP 3=STALE
  4=UNKNOWN`; `usage-check.sh` prints the same. `est` = last sample + every session's transcript cost
  since; `line` is the dynamic stop line (≈ 95–99).
- `orch -t <task> usage wait` — background, silent; ends only on an event (dispatch step 3).

Never hand-roll cache parsing or compare a raw % to a fixed number: the line moves.

| State | Action |
|---|---|
| `OK` | Normal pace. |
| `WARN` (`est` within 5 of the line, or < 30 min to it) | Slow down: sequential not parallel implementers (a director + implementer pair counts as one), planner at `opus/high`; `fable/high` only when already earned by § Tier selection (user, roadmap, planner flag, design failure), batch findings instead of round-tripping small ones. Tell the user, log it. |
| `STOP` (`est` ≥ line) | Pause — procedure below. |
| `STALE` / `UNKNOWN` | Treat as `WARN`. A stale low number misleads. |

7d is advisory: at 7d ≥ 90% or `7d_proj` ≥ 100, tell the user; never pause on it alone. A user override
(e.g. "spend the window fully"): record `usage_override` in `status.md`, pass `--line N` to the wait, log
the reading before each spawn (`orch spawn` has no override flag: for a `STOP` the user allowed, use
`orch journal`).

### Dispatch protocol — every spawn

1. **Pre-flight and journal, one call:** `orch spawn <role> --agent <agent> --tier <tier> --steps <steps>
   --reason "<why>" --alt "<alternative>" --tradeoff "<one line>" [--basis "<text>"]` (the basis is required for a tier above the role's default) runs the estimator, then writes the
   `tier_choice`, `escalation` (when raised: add `--escalation proactive|post-failure --from <tier>
   --trigger <trigger>`) and `spawn` lines. `STOP` → exit 2, nothing written: don't spawn, pause. An implementer,
   code-reviewer, security-reviewer or director (also `--reused`) is refused (exit 2) unless a brief of its kind exists, and a new one
   (`orch brief` again) when its previous run returned `done`: brief first, then spawn. A re-spawn after a run that did not end
   `done` (a failed `--reused` send, a `stopped` or `failed` role, a replacement, a usage re-spawn) goes on the brief it already had,
   and a lite task's implementer is not checked (LITE.md). `--no-brief "<why>"` is only for when `orch brief` cannot be used
   (§ The `orch` CLI, old-format tasks).
   `WARN`/`STALE`/`UNKNOWN` warn once: act on it. It also prints `usage wait: armed (pid N)` or `not armed`.
   An implementer whose previous pass did not return `done` also gets a live-writer check (not `--reused`); `live writer: …` in
   the output means that pass may still be writing in the worktree. Don't send the Agent call yet: wait for the earlier agent's
   notice, or stop it (`TaskStop` with its task id, else `SendMessage` it to checkpoint and stop), look at the worktree, then send
   this spawn; never run `orch spawn` again for the same pass. That earlier agent's notice (a `TaskStop`'s too) is not this spawn's
   finish: no `orch return` for it, only for this spawn, once its own agent finishes. If the earlier pass did the work, `orch return
   <role> --outcome done` (it closes this unsent spawn) and journal a `judgement` saying so; don't send it. If the evidence is not
   a writer (your user's own shell), send it and journal a `judgement`.
2. **Spawn** the subagent in the background.
3. **Notify, don't poll.** If `not armed`, start `orch -t <task> usage wait` with Bash `run_in_background`
   in the same turn, then wait; no `ScheduleWakeup` ticks while armed. "failed with exit code N" is its
   event, not an error (output file: only to name the CHECKIN role): `2` STOP → pause · `10` RESET →
   resume · `11` CHECKIN → step 5, re-arm · `12` REFRESH → re-arm only (`noop`) · `13` ENDED → re-arm unless
   the task ended · `0` already armed → nothing · `4`, other codes, `killed` → no monitor: one `ScheduleWakeup`
   tick ≤ 8 min running `orch usage` with check-in on silence, re-arming the wait once. Two exits < 60 s
   apart (not 2/10), or the re-armed wait failing again → ticks until the next resume; tell the user once.
   Never `TaskStop` the wait when a subagent returns; at task end only if `orch end` didn't end it.
   **A task notification is a finish.** One whose summary says `Agent "…" finished` (or `failed`, `stopped`,
   `killed`) means the subagent is done: run `orch return <role>` at once, whatever its row says. Only a summary ending
   `is waiting on its own background work` is interim, even with a hand-back report beside it: no `orch return`; keep
   waiting for the role's next notice or the `final=job-ended` CHECKIN.
4. On `WARN`/`STALE`: log, tell the user, apply the slow-down rules; don't stop the subagent. `STOP`: pause.
5. **Check-in on silence** (a CHECKIN exit, or a fallback tick): if the running role's last `log.md` line
   is older than the check-in interval — 30, 60, 120, 120 min (four) after each check-in on that
   spawn — read its last log lines, the tail of `notes.md`, and `git -C <worktree> log -3 --stat`.
   The CHECKIN line decides progress (`progress=commits|log|files|none|waiting|unknown none_streak=<n>`):
   `progress=commits` (the worktree HEAD moved), `progress=log` (the role wrote new `log.md` lines) or
   `progress=files` (an output it writes in the task dir changed: `notes.md`, `review.md`, `security-review.md`,
   `plan.md`, `roadmap.md`, `plan-review.md`, `visual-*.md`, files under `sketches/`, `guides/`, `artifacts/`),
   `progress=waiting` (it waits on its own background work and has not woken; progressing at any `none_streak`), or
   `none_streak` 1, is progressing: log `check-in: ok`, back off. Uncommitted worktree edits don't count.
   `none_streak` ≥ 2 (two check-ins in a row with none of that) is looping;
   `progress=unknown` (no worktree or no baseline yet) → judge from the files you read, as before.
   Looping: `SendMessage` it to checkpoint in `notes.md` and return `blocked` with `need: stuck — …` (it reads it at its next tool call); if
   nothing lands within one tick, `TaskStop` it and checkpoint from its files yourself, then work the
   rung ladder with a sharper brief (a tier raise: `post-failure`, trigger `blocker`).
   Journal a `checkin` line either way. Check-ins read files, never the transcript.
   **`final=<state>` in the CHECKIN line** (`CHECKIN role=<r> silent_min=5 interval=5 final=done ...`): the
   role's row is `done`, `blocked` or `failed` but its spawn has no `orch return` yet, so you never saw it
   finish. Don't judge progress: run `orch return <role>` now (Checkpointing contract), then act on its outcome. It fires once per
   spawn, 5 minutes after the row went final, whatever check-ins came before; it is not one of the 4 silence check-ins;
   a `waiting` row never fires it. It is held while the role waits on its own background work, up to 6 h after that
   notice (a `Monitor`-only wait reports `final=job-ended` within its 30-minute expiry). A row older than the role's
   wake (a resume, a reused send) gets the silence check-ins while it works; it fires after them, or once it is hung.
   **`final=finished` in the CHECKIN line** (`CHECKIN role=<r> silent_min=<n> interval=2 final=finished ...`): the
   harness's own task notice says the subagent finished, 2 minutes ago, and no `orch return` followed, whatever its
   row says. Run `orch return <role>`. If it refuses because the row is not final (`in_progress`), the role stopped
   without a checkpoint: read its files and `git -C <worktree> log -3 --stat`, then
   `orch return <role> --outcome done|stopped` by what landed, and go on (a `stopped` role is re-spawned from its
   last checkpoint, after `orch spawn`, whose live-writer warning applies). It fires once per spawn and is not one of the 4 silence check-ins.
   **`final=job-ended` in the CHECKIN line** (`CHECKIN role=<r> silent_min=<n> interval=2 final=job-ended
   agent=<agent id> ...`): the role's background work ended or reported (a `Monitor` event or expiry too) <n> minutes
   ago and it slept through it. `SendMessage` that agent id `orch: your background work ended or reported at <time>;
   continue your assignment from where you stopped`. No `orch spawn`, no `orch return`; journal a `checkin`. It fires
   once per waiting notice and is not one of the 4 silence check-ins.
   **`progress=hung` in the CHECKIN line:** the subagent has sent no notice (or woke after one) and its
   transcript has not been written for 20 minutes, with no tool call still waiting for its result (a role waiting on its
   own job, in a long command or at a permission prompt is never hung). Treat it as looping: `SendMessage`, then
   `TaskStop`. It counts as one of the 4 silence check-ins and fires once per spawn. `final=finished`,
   `final=job-ended`, `progress=waiting`, the hold and `progress=hung` don't exist for parallel spawns of one role type
   (`implementer:<part>`): the harness record cannot tell them apart.

**Index rebuild pause.** Two triggers call `orch:graph`.

- **Pre-plan call (yours):** once before each plan, in every mode: step 4's planning (standard, lite,
  interactive) and each program milestone's detail plan. Ask it for a `pre-plan` run on the
  repository's main checkout (`--repo <path>`). It counts tracked files with an indexed extension and
  stops with `no indexable files` when there are none; otherwise it builds when there is no index and
  rebuilds when the index is stale or behind HEAD (`commit` ≠ HEAD), and leaves a current one alone.
  It is also the call that may install a missing `orch-index` binary. Log the result:
  `orch set --log "pre-plan index: <state>"`.
- **Stale hint:** when the explorer's reply says the index is stale
  (`index unavailable: stale … (refresh: orch:graph)`) on a repository that has an index. Never for
  `no index`, `binary not found`, an index that is only behind HEAD (`index at <sha> + delta search`)
  or a stale line without the refresh hint (the explorer omits it in a linked worktree, where a rebuild
  would make the main checkout's index stale). Only the pre-plan call handles those states.

Never at any other time or automatically. Never two at once, and never while another index run is in progress (a live
`<git-common-dir>/orch-index/indexing` marker, or a running `orch:graph` spawn).
`orch:graph` installs a missing binary only when the caller did not ask for check only,
`ORCH_INDEX_AUTOINSTALL` is not `0`, `ORCH_INDEX_BIN` is unset or empty, no `orch-index` is on `PATH`,
and `~/.claude/orch-data/bin/orch-index` does not exist; it then runs `orch-install-code-index.sh`
once (Bash timeout 300 s) and, if `stats` still fails after that, reports the script's last line and
stops. Point it at the repository's main checkout, never a task worktree (from a linked worktree it
does not rebuild). Spawn it in the **foreground** (it writes
`<git-common-dir>/orch-index/indexing` for the rebuild, removes it after, and the explorer's first
command waits on that marker). While an `orch:graph` spawn runs, spawn nothing else (no explorer, no
implementer, no reviewer) and do no exploring of your own. The same binds `orch:planner` when it calls
`orch:graph`. This is instruction-level: another person's session, or a role that never reads this
rule, is not blocked.

### Pause on STOP

1. `TaskStop` the running subagent (on a visual step, both the director and the implementer).
2. Checkpoint its progress in `status.md` (`blocked`, why); set `task_state: paused_usage_limit`; log the
   estimate: `orch journal pause usage_5h:=<N> --set task_state=paused_usage_limit --log "paused at <N>%"`.
3. Tell the user in one line: what paused, at what %, that it resumes automatically.
4. Arm `orch -t <task> usage wait` in the background: seeing `paused_usage_limit` it stays silent and exits
   `10` once the window has rolled over. Then re-spawn from the `status.md` checkpoint, journal `resume`
   (restoring `task_state`), re-arm. Other exit: `ScheduleWakeup` at `reset_5h` + a few minutes (clamps to
   60–3600s — chain; no epoch: every 15–20 min) running `orch usage`; a drop of > 5 points since the pause
   = rolled over, else `noop: true`.

A pause the **user** asks for is `task_state: paused_user` (`PROGRAM.md` § 2, after the milestone is closed): it never resumes by
itself, `usage wait` does not watch it and `orch current` asks about it.

This self-initiated pause is the **only** automatic resume. A hard crash (API error, closed
terminal, cutoff before you paused) is not: the user re-invokes, and you resume from the files.
Never tell the user otherwise.

## Escalation ladder

A role that can't resolve something — missing context, ambiguous requirement, unauthorized design
choice, unconfirmable fact — stops, sets `blocked`, writes what it needs into `status.md` notes and
`log.md`, and returns. You then work down, in order, without skipping:

1. **Answer it yourself** if you know or can check it in a moment.
2. **Spawn for it** — usually `orch:explorer`; or a planner revision, a targeted reviewer question, a
   fresh side-investigation.
3. **Ask the user** only when 1 and 2 produced no real answer. A blocker that is a **reversible**
   choice, **outside every sensitive area** (step 5 list) and contradicts **no recorded user
   decision** isn't asked: take the recommended option and continue, recording it —
   `orch ask "<question>" --options "A :: what it does|B :: what it does" --recommended A --reversible yes --assume A` (status `assumed`,
   journaled, in every later brief, listed in the digest). Any other question is parked with a
   notification (next section); only the steps that depend on it wait.

Log every rung tried, including failures. Inside a sensitive area (list in step 5) the bar is
stricter: no role guesses, under any time pressure — and nothing is assumed there.

## Review loops

One rule for every loop that goes round and round until something is clean. A **round** is one reviewer pass over
work that must be fixed before the task goes on. Each loop keeps its own cap; **this table is the only place a cap
is written**, and the other files point here.

| Loop | Cap | What starts a round | At the cap |
|---|---|---|---|
| Code review (step 9) | 3 rounds | a review whose blocker chain ended on a passed check: one **fresh** round N+1 (round 1 is the first review). Should-fix alone never starts one, nor does a nit. A commit landing after a review or check passed also starts one, unless every path it changed is docs-only (below) | stop: no fourth round at the same tier (step 9) |
| Code review fix-and-check cycles (step 9) | 3 per round | any finding left open (blocker or should-fix, routed or new) at the review or at a check: one more fix batch, then a check by the same reviewer. A docs-only commit after a passed review or check also takes one of the 3 checks (below). Checks are not rounds | a blocker still open: never raised; step 9's stop, a parked question (`orch ask`) for the user, whose answer lets round N+1 be briefed; only should-fix open: parked with `orch follow-up` first, then the check journaled with the parked findings not counted, and the review passes (below) |
| Security review (step 9) | 3 rounds | any routed security finding; all are routed, except a `low` the reviewer marked `fix: optional` (it parks with `orch follow-up --severity low` and is journaled as not counted; `orch merge` needs 0 counted nits) | same stop |
| Lite mode (`LITE.md`) | 2 rounds | as code review | switch to standard and go on from round 3 |
| Director, per item (`orch:director`) | 2 redo rounds | a redo verdict, or a `stuck` | record both variants; pick or escalate (the director's file); never a third |
| Plan reviewer (`PROGRAM.md` §1.3) | 3 passes | a `blocker` finding | a parked question: the open blockers go to the user |

- **Raising a cap** (a loop that is converging, one more round is cheaper than a restart): an orchestrator running
  at Opus level or higher decides it alone, with no alert, and journals it (`orch journal override what="<loop> cap
  raised to N: <why>"`). Any other orchestrator parks a question (`orch ask`). Never raise a cap to repeat the same
  failing fix at the same tier. **The fix-and-check cycles row is never raised**, by any orchestrator: a blocker open
  after cycle 3 is the user's call.
- **Code review is fix, check, then a fresh round after a blocker.** One review's blockers and should-fix always go
  to the implementer in **one batch**; a batch plus its check is one **cycle** (3 per round). What follows:
  - **The check.** After any review with something open, `orch brief review --check` (same round number,
    `check:=true cycle:=K`, its own brief) has the **same reviewer** read only the fix commits; step 7 says how it is
    resumed. A check is not a round and does not touch `review_round`. `--check` refuses (exit 2) after a review that
    left nothing open, after a check that left nothing open (that commit takes round N+1), and as a 4th check of one
    round, except the docs-only case below. The first check keeps the range from the review's sha; check K starts at
    check K-1's sha.
  - **Anything open at a check** starts the next cycle: a routed finding the check reports **not fixed**, a new
    **blocker** or a new **should-fix**. Route all of it as one batch (`orch brief fix` prints the cycle route,
    climb or stay: `TIERS.md` § Fix rounds), then check K+1. Every new finding a check raises carries
    `cause: from-fix | other` (`templates/review.md`). A new **nit** rides along in that batch, never opens one: it
    goes to follow-ups or the digest otherwise (step 9). `orch brief review` for round N+1 refuses
    while the latest check left something open.
  - **Nothing open at a check** ends the chain. If round N or any of its checks held a **blocker**, brief one
    **fresh round** N+1 (`orch brief review`): its range runs from round N's reviewed sha, the reviewer reads the code
    around the fixes and does not re-raise closed findings. `orch merge` refuses a blocker chain that ends on a
    check, so the fresh round cannot be skipped. A chain that only ever held should-fix passes at the clean check.
    The fresh round counts against the round cap: one due after round 3 follows the raising rule like the tip-moved
    case below (Opus level or higher: raise and journal `override`; any other orchestrator: `orch ask`), never silent
    and never skipped. In lite the round cap is `LITE.md`'s switch to standard.
  - **At the cap** (check 3 still open): this cap is never raised.
    - A **blocker** open is step 9's stop: park a question (`orch ask`) whose options name the disputed or stuck
      finding; a fresh `fable/high` pass happens only if the user picks it there. After the user's answer
      (`orch answer`), whatever it chose (a further fix, or a ruling that the finding is not a defect), `orch brief review`
      briefs round N+1 over the open blocker, range from round N's reviewed sha. A ruling is written into the finding's
      `resolution` in `review.md` and passed in the round's `--extra`, so the round N+1 reviewer sees the finding as
      closed and does not re-raise it. Without an answer recorded after
      check 3 it refuses (exit 2), and `--check` stays refused. Round N+1 counts against the round cap.
    - Only **should-fix** open: park each with
      `orch follow-up "<text>" --finding <id> --severity should-fix --file <path>` (in `<repo-name>/follow-ups.md`, plus a
      `follow_up` journal line) **first**, then journal check 3 with the parked findings not counted
      (`should_fix:=0 verdict=pass`). A line already journaled with the open counts is replaced by journaling that cycle
      again with explicit `cycle:=3`; the later line replaces the earlier and uses up no cycle. Parking changes no
      journal line by itself.
    - The review then passes, unless the chain held a blocker: that still needs the fresh round above.
  - **The tip moved after a review or check passed** (a gate failure fixed at the tip, a security fix commit): the
    passed line no longer covers the tip, and `orch merge` needs a code line at the tip. Brief a real round N+1
    (`orch brief review`, narrow range from the last reviewed sha), not a check. It is counted in `review_round`
    and against the cap, so at the cap it is the raising rule above (Opus level or higher: raise and journal
    `override`; any other orchestrator: `orch ask`), never a silent extra round (step 9's stop).
  - **Docs-only exception.** When every path changed since the last code review line matches the repo's `docs-only`
    globs (`policy.md`; renames and deletes count by both paths) and no fresh round is owed (the round and its checks
    held no blocker), `orch brief review --check` is allowed instead: it uses one of the round's 3 cycles, the range
    starts at that line's sha (use the default range, not `--range`), and the brief tells the reviewer to check the
    commits for accuracy, secrets and private data. A refusal names why the range does not qualify. With
    `- docs-only: none` or a code path in the range, the rule above applies unchanged.
  - `verdict` is `pass` only with zero findings open. Pre-existing findings go to the digest, as before.
- **Security stays on rounds.** Every routed security finding is fixed and re-reviewed as the next round of the
  security loop; there is no check lane for it. The one follow-up lane is the `low` the security reviewer marked
  `- fix: optional` (no exploit path, no data exposed, reason stated: `templates/security-review.md`): park it with
  `orch follow-up "<text>" --finding S<n> --severity low --file <path>` and journal the round with it not counted
  (`nits:=` the open count minus the parked); every other `low` is routed. Round 2 and up resume the same security
  reviewer (step 7), nothing else changes.
- **Severity does not depend on the loop.** A reviewer rates a finding by what it does, never by whether the
  rating would start a round. The definitions of blocker, should-fix and nit are in `templates/review.md`.
- **Commits.** Every fix is committed before the implementer returns, one commit per finding or per batch of one
  class. The review range sees only commits, so `orch brief review` refuses a dirty worktree.
- **The gate repeats at every new tip** (step 8 says when it starts: beside a real review round, and after a fix batch's check
  passes, not beside the check), except that a passing gate, and the
  last passing security round, stand across commits that are all docs-only (`orch merge` checks it).
- A task started before this rule keeps working: a journal without `check` lines just has no checks yet, and a check
  line without `cycle` reads as cycle 1. A review file without `cause:` or `fix:` lines reads as before (a missing
  `cause:` reads as from-fix), and a repo with no `docs-only` line gets the default. Apply the rule from the next review on.

## Checkpoints and questions

Ask the user only what they must decide. Park a question: `orch ask "<question>" --options "A :: what it does|B !! why
it can't be explained" --recommended A --blocks <steps> --reversible yes` (`--blocks`: step ids, `all` (default) or `none`;
`--topic` a short title, default the first 60 characters; `--group` a name that batches related questions) and keep
working on everything it doesn't block; `orch answer <qid> "<answer>"` resolves one, `orch answers <qid> "<answer>" <qid>
"<answer>" …` several at once (all or nothing). Every option is `Label :: explanation` or `Label !! reason` (3 or more words,
never filler such as "n/a" or "obvious"); the recommended option and every option of a `--reversible no` question are
explained, never given a reason. There is no cap on options or questions; `orch ask` warns at 20 open questions and still
parks, so group related ones and merge duplicates. `orch status --json` carries each task's questions for orch-pane.

**Dependent questions.** A question that matters only for one answer of an earlier one is parked after it with
`--show-if "Q<n>=<label>"` (`orch ask --show-if`; repeatable, all must hold; `Q<n>=A,B`: any of those). It names only
questions already parked (a lower id) and their option labels, never Hold on; it takes their group; `--assume` does not
combine with it. It waits until the earlier answers call for it, and its `--blocks` steps stay blocked meanwhile. Once an
earlier answer goes another way it is not needed: it is not asked and blocks nothing. `orch answer` and `orch answers`
refuse a question that is not shown.

**Changed answers.** The user can change a sent answer in orch-pane; when they ask you to, run `orch answer <qid>
"<answer>" --change` (never with `--via pane`, which is the pane's). The old answer is kept, and a later answer the new one
no longer calls for is taken back. On a change wake (`orch-pane: the user changed the answer to Q<n>…`) or a `changed:`
line from `orch checkpoint`, first tell the user what was already done on the old answer and what you will redo. Work that
cannot be undone (a merge, a push, a deletion, a message sent) is reported to the user, never silently redone. A role still
running on the old answer is stopped or its result redone: say which. A dependent question the change removed is not
asked; one asked again shows its earlier answer.

**Panel questions are mandatory, and only there.** With this skill loaded, every question for the user (a role's, a skill's
such as the `orch:init` skill's, the plan gate's or your own) is parked with `orch ask` and answered in orch-pane. Never ask it in
text, never with `AskUserQuestion` (an orch hook refuses it while a subagent of this task is running: a pop-up holds
every notification, a finish notice included, until answered), and never repeat a parked question's options in your reply. Write each option for
someone who has not read the code: say what changes for the user, explain any technical term, and add an example when it
is still abstract. A critical change (destructive, hard to reverse, wide blast radius; `--reversible no`) has no
`--recommended`, and each option says what will happen, with a before and after. Add `--multi` when several options may be
chosen together (at least two options; the answer is the chosen labels joined by `|`, e.g. `orch answer Q3 "A|C"`;
`--assume` and `--auto` never apply). The panel records answers with `orch answers`; end your turn after parking and carry
on when they arrive. Only session startup (the mode choice, an `orch current` `ask`), which predates the task, is asked as
the global block says.

**Checkpoint** (`orch checkpoint`) after plan approval, after each milestone or review point, and before
the merge. None open → continue, no notification. Some open → keep working on what they don't block;
only when nothing independent is left, `orch checkpoint --ask` lists the first 10 open question ids and topics by blocking order, then how many more stay
parked: tell the user, in a line, that they are waiting in orch-pane, end the turn, and when the answers arrive (the panel
runs `orch answers`) repeat for the rest.

At each of these checkpoints `orch` may print a `next:` line about the session's size or a fresh start: § Fresh start,
compaction or nothing says what to do with it.

**Fresh start, compaction or nothing.** All of this applies only while the orch-pane tool `mcp__orch__fresh_when_idle` or
`mcp__orch__compact_when_idle` is in your tool list (ToolSearch it if deferred); without them (no pane) ignore every `next:` line
and do none of it.
- **At a task boundary the fresh start is automatic.** The four boundaries are plan approved, milestone end, task end and task
  start. orch marks the session at each (`orch set`/`journal`/`end`/`init`) and orch-pane starts it fresh when the turn ends and
  nothing runs, if the session is big (`fresh_boundary_k`, default 100K tokens; `fresh_boundary` `auto`, `suggest` or `off`). A
  `next:` line from `orch` (a boundary command, `orch checkpoint`, or `orch return`, which is the idle point after a busy wait)
  is followed at once: call `fresh_when_idle` (no arguments; with a boundary due it answers `a fresh start is due (<boundary>): end
  the turn now and spawn nothing`; it also makes sure the pane acts on it), then end the turn, after any reply you owe the user.
  Spawn nothing and start no work first: the pane swaps only when nothing runs, and wakes you once (not after the task's end).
  Then run `orch resume <repo>/<slug>` and continue from its packet. A `next:` line saying the user may start fresh (setting
  `suggest`), and a pane message saying no fresh start was needed: carry on.
- **Never put a boundary command and `orch spawn` in one Bash call**, and never spawn later in a turn where a boundary command
  printed a `next:` line (end the turn instead): a spawn is journaled before the Agent call, so ending the turn between them
  would leave a recorded agent that never ran. With no `next:` line nothing is pending: carry on and spawn as usual.
- **Inside a milestone you choose, at a checkpoint** and only when no subagent runs and no spawn is in flight. A big session's
  `orch checkpoint` prints a `next:` line (size at or over `fresh_threshold_k`) asking for the choice:
  - everything you need is in the task files (`plan.md`, `notes.md`, `status.md`, `log.md`): call `fresh_when_idle` (no
    arguments); it answers at once. `will start fresh after this turn`: end the turn. The pane replaces the conversation by one
    note from orch (the old one stays resumable with `/resume`) and wakes you; run `orch resume <repo>/<slug>` and continue from
    its packet. `will offer the user a fresh start`: carry on, the user decides. `not needed: …` (a small session, or a fresh
    start already made in this step) or `off`: nothing to do; compact only if the next bullet applies. `busy: …`: nothing
    changes; carry on.
  - useful talk is not yet on disk (a decision, a finding, the user's wording): write it to `notes.md` first when it can be, and
    then it is the first case. Only talk that cannot be written down: call `compact_when_idle` with `instructions` naming what the
    summary must keep (the task directory, the current step, open decisions), then end the turn: the pane compacts once, between
    turns, and wakes you.
  - a small session: do nothing.

Afterwards (a fresh start or a compaction) re-read the state from `orch` (`orch resume`, `orch status --json`, `status.md`,
`log.md`) and trust that, not memory. A refusal (it says why) is not retried before the next checkpoint. No tool, or a refusal,
changes nothing: carry on as without it.

**Message formatting (optional).** orch-ui can redraw your finished replies for the user in a structured layout. All of this
applies only while `mcp__orch__set_message_format` is in your tool list, loaded or deferred; without it, do none of it. **Mark
important replies:** when your final reply is a plan or gate summary, a question or blocker that needs the user, step or task
results (also when nothing is waiting on them), the final digest, a benchmark or review result, or a status overview the user
asked for, start it with the line `<!-- orch-ui -->` on its own, before any other text. Leave progress notes, acknowledgements and
one-sentence answers unmarked, and never mark text for agents, files or tool inputs. Write the rest of the reply as usual; orch-ui
removes the line and the user's setting decides what is redrawn. Only when the user explicitly asks about the formatting, call
the tool (ToolSearch it if deferred). "Show raw", "give me unfiltered": `format: "raw"`, which shows the latest message as written. Pass `scope: "session"` only when their
words cover more than that message ("turn off orch-ui", "stop formatting", "keep it raw from now on"). "Format that", "show that
in orch-ui", or asking for the formatting back: `format: "formatted"`, which also formats the latest reply if it was left as
written; never write the reply again. A request to explain better ("I don't get it") is not about formatting: explain better and
leave it on. Text between agents is never rewritten.

**Hard stops** — the only things never parked or assumed; ask or report at once: sudo, an exclusive VM
or device, a paid action; a destructive operation outside the task's worktree; **push**; an upstream PR;
a merge the guard refuses (`orch merge` exit 2); a usage `STOP`; three strikes after rungs 1–2. Every other
question parks (an irreversible or sensitive-area blocker, a roadmap revision, a `you` stop,
disputed findings after round 3, a director escalation, step 7's pilot gate): only the steps that depend on
it wait; the loop stops only when every remaining step does. The plan gate (step 4) is asked at once:
nothing after it is independent.

**Notifications:** `PushNotification` (≤ 200 characters; load it with ToolSearch if deferred, skip
silently if unavailable) only when the user has something to act on or should know: a question just
parked, an auto-merge (sha and revert command), a hard stop, task end — never routine progress.

## Decision journal and retro — for later analysis

Two files record what you decided and why; both are written only by you:

- **`journal.jsonl`** — one JSON line per event (kinds, types, when to write each, hand-append
  fallback: `templates/journal.md`). Choices carry the **real** `reason` and the `alternatives` you
  weighed — written at the moment you decide, not reconstructed at the end. `orch journal <kind> k=v
  k:=json` appends and validates (`k:=` is raw JSON; `--set F=V` / `--log TEXT` also update status.md /
  log.md); `orch spawn`, `return`, `ask`, `checkpoint`, `merge`, `end` write their own lines.
- **`retro.md`** — when the task ends, however it ends (merged, declined, abandoned, handed to the
  user): predictions vs outcome, what cost the most, how sketches fared, what you'd do differently
  (`templates/retro.md`).

`log.md` stays the human narrative. Don't let journalling delay the work: one line per event, no prose. `orch-stats.sh` aggregates every journal.

## Direct edits

You may fix the genuinely trivial yourself (typo, stale comment, one-line doc fix, behaviour-free
rename) and log it. Never behavioural changes, sensitive areas, or anything outside the plan; when
in doubt, route it through the pipeline.

## Security ledger

`<repo-name>/security-ledger.md` holds the repo's security findings across all tasks; the reviewer owns it
(`templates/security-ledger.md`). Give its path to every `orch:security-reviewer` spawn (it may not exist yet), in the `--extra` file of `orch brief security`.

## Lessons learned

When a role is confidently wrong in a way a future agent repeating would be **a real problem** — a
confirmed bug with a pattern behind it, a false plan assumption, a user correction, a guess that
should have been verified — record it. The bar is critical-only (most fix-round findings don't
qualify); when in doubt, don't write it. A directive for one task only is not a lesson: it goes in that task's plan.

You are the sole writer, and you write with `orch lessons add`, never by editing `LESSONS.md` (it is generated from
the lesson files; `orch lessons index` rebuilds it, `orch lessons check` compares). Global if the mistake could recur on
another codebase (`--scope global`); repo if it's tied to this repo (`--scope project`; prefer it when unsure). One file
per lesson, from `templates/lesson.md`. What you supply (flags: `--scope --role --title --summary --lesson --quote
--review-by [--exempt] [--task] [--what-happened] [--actually-true]`):

- `role` — who the lesson is for: the role that went wrong (`planner`, `implementer`, `code-reviewer`, …, `orchestrator`).
- `summary` — the instruction itself, one line, at most 200 characters ("verify X with Y before Z"), not a topic or a
  story; it is what a brief shows, so it must be enough to act on.
- `lesson` — the full instruction, with the detail the summary cannot hold; `what happened` and `what was actually true`
  (optional) keep the evidence.
- `quote` — the user's own words when the lesson comes from a user correction, in double quotes; otherwise
  `none (observed: <where you saw it>)`.
- `review-by` — a date (YYYY-MM-DD) by which the lesson is looked at again (`orch lessons audit`).
- `exempt` — `no`, or a reason: only for a rare-event rule that must outlive disuse (a lesson that is rarely cited but
  must not expire).

A brief carries one index line per lesson (summary and the file's path); open the lesson file when a line applies. When a
lesson line changes what you do, run `orch cite <id> --for "<what it changed>"` (`orch lessons usage` counts these; a
brief that carries the line, or a read of the file, is not use).

**Promote, don't just log.** If the lesson changes a role's standing behaviour, edit it into that
role's source, `plugin/skills/orchestrate/roles/<role>.md` in this plugin's source repository (or this skill, for orchestrator behaviour), and run
`scripts/build-agents.py plugin/skills/orchestrate/roles plugin/agents` in the same change — never `plugin/agents/*.md`, which are generated and
overwritten by the next build; then `orch lessons promote <id> --to "<where it now lives>"`, which adds the row to
`lessons/PROMOTED.md` and moves the file to `lessons/archive/`. Open lessons are only those not yet promoted anywhere.

**Audit.** `orch lessons audit` (read-only) flags a lesson as `stale-name` (a backticked path or `orch` verb that no
longer exists), `review-due` (`review-by` is past), `unused` (60 days after the tracking date, not exempt, no citation
since it) or `invalid`; a repo scope whose checkout it cannot find is reported "not checked". Take each flagged lesson to
the user with its summary, date and scope: keep (set a new `review-by`), fix, or `orch lessons archive <id> --reason
"<why>"` (`orch lessons restore <id>` brings it back; nothing is deleted). An exempt lesson is rechecked, never archived
for disuse.

## Procedure

Every spawn below follows the **Dispatch protocol**. In lite mode, read
`${CLAUDE_PLUGIN_ROOT}/skills/orchestrate/LITE.md` first and apply its differences at steps 3, 4, 5, 7 and 9; in interactive
mode, read `${CLAUDE_PLUGIN_ROOT}/skills/orchestrate/INTERACTIVE.md` first and apply its differences.

### 1. Confirm the mode

The global block (`~/.claude/CLAUDE.md`, "Orchestration mode") asks which mode and loads this skill; these are the rules
behind that ask. **Offer it** before a new feature, a bugfix or refactor spanning several files, or anything that would
warrant a written plan: interactive (this session plans with the user), standard, lite (small, low-risk tasks) or normal
single-session. **Recommend interactive by default** for non-trivial work and put it first; recommend another only when the
task clearly fits it, and say why. List only those four modes (a global rule that adds an option to every question does
not apply to this one). Never pick for the user, even if a memory says to skip the question (§ What decides: auto-memory decides nothing); ask once, then get on with it.
**Don't offer it** for questions, read-only research, trivial edits, or when the user already dictated the approach: say so
and just do the work. If the user didn't say standard, lite or interactive, recommend one against the lite eligibility
rules and let them pick. Choosing a mode *is* the request to orchestrate, so the task runs in a git worktree by default
(step 6), even if the user otherwise avoids worktrees.
In a managed project agent (its prompt carries `agent.md` of the project-agents skill) the mode is the one its first task names,
else standard: ask no mode question.

### 2. Resume check — always first

`orch show` lists the active tasks of every repo (`ACTIVE.md` is the same list: generated, never edit).
`orch current` maps this directory, or a worktree of it, to its tasks and prints an `action:` line: `resume <task>`
for one live task, `ask` when it is stale, uncertain, touched in the last 15 minutes or one of several, `none` otherwise.
Unless a task resumes by itself it also lists the terminal sessions orch recorded for this folder that drive no task (setting `session_tracking`,
default on) after `sessions here`; with no task here, exactly one of them, not live in another terminal and active in the last 24 hours, gives
`resume-session <id>`, any other non-empty set (several, older, or live elsewhere) gives `ask`. It runs when this session has nothing in
progress and the prompt only asks to pick up pending work ("resume", "continue", "start", "carry on", "where were we", or the
same thing in other words); a session already working on something means "continue" is carrying on with that work, and a prompt that
names other work is that work, not a resume. The outcomes:
- `resume <repo>/<slug>`: resume that task without asking.
- `ask`: ask the user which of the listed tasks to resume (the startup choice, asked as the global block says); listed sessions are
  more choices, "start new" another.
- `resume-session <id>` (also a session the user picks from an `ask`): run `orch resume --session <id>`, read the packet, tell the user where
  that session stood, then carry on as a normal session: no task directory, no `orch init`, no roles and no spawn (a session that is not an orch
  task never enters the pipeline); an orch task only when the user asks for one (step 3).
- `none`: say no task is active here and name the other repos' tasks it lists; if the project has its own hand-off file
  (`docs/STATE.md`, `STATE.md`; under `.agent/` when the repo has a `.agent` link), offer its next step.

If a task matches this work, `orch resume <repo>/<slug>` prints a packet (its one write is the `driver_session` field of `status.md`, so
the pane shows the task for this session; times are kept); read it (an old layout it can't read: `status.md` and `log.md`) before anything else, tell the user where things
stand, and resume from the last incomplete step. Never restart a half-done task or make a second dir for it.
If the packet has an `interrupted:` section (roles an earlier session left `in_progress` or `waiting`, each with the commits
since the spawn, the uncommitted files and its last log line), read it before any spawn: continue each such role from its
worktree, never from scratch: `orch brief` again for its step with `--extra` naming that worktree state, then re-spawn it. Never
re-spawn it before the packet has been read.

### 3. Create the task directory

Before spawning the planner, create it with what's known (slug, repo, base branch; no worktree yet):
`orch init <repo-name> <task-slug> --repo-path <repo-path> --base <base> --mode standard --request "<request>"`
seeds `status.md` (`task_state: planning`) and `log.md`, journals `task_start`, refreshes `ACTIVE.md`.
A prompt starting `orch-pane: the user pressed "Make it an orch task"` (the pane's button on a session that is not an orch task) asks
for this now: the request is the work this conversation has been doing, ending `promoted from session <id>` (`$CLAUDE_CODE_SESSION_ID`; if it
cannot be read, `promoted from this session`: `orch init` records the id as `driver_session`); say the task name, then go on from step 4 (the
mode as step 1 settles it).

### 3a. New repository — offer orch:init

Applies only when the repo is new or empty, by the `orch:init` skill's *When it runs* test (do not
restate it here). For any other repo skip this step: nothing below changes its flow, and nothing about
init is logged or journaled (only an offered-and-answered init gets `init: set up` / `init: skipped`). Load the
`orch:init` skill (`${CLAUDE_PLUGIN_ROOT}/skills/init/SKILL.md`) and run its mode `new` through its hand-off:
it restates the project, offers the setup with a strong "don't skip" line, asks one question batch,
shows the proposal, and has the `orch:init` agent write the files in the repo's main checkout on the
base branch with one commit. The user may skip; journal the choice (`override` if they skipped against
the recommendation, else `judgement`) and log `init: set up` or `init: skipped`. Then go on to step 4:
if set up, the planner's brief names `CLAUDE.md`, `docs/STATE.md`, `docs/DECISIONS.md` and
`~/.claude/orch-data/tasks/<repo-name>/init.md` as required reading (with the switch on, init puts the first three in the private
store, linked at the same paths), and the init commit is the base the
plan is made against; after a skip those files do not exist and the brief omits them.

### 4. Plan

Read both lessons indexes (`~/.claude/orch-data/tasks/LESSONS.md`, `~/.claude/orch-data/tasks/<repo-name>/LESSONS.md`)
— each independently, so a missing one can't skip the other. An index line is a summary; open the lesson file it points to when the line applies. A scope not yet migrated is still the old single file, read in full. Also read `~/.claude/orch-data/tasks/<repo-name>/follow-ups.md`
if it exists: should-fix, nit and optional-low findings earlier tasks parked (`orch follow-up`, § Review loops). They are planning
input, not work: offer one to the user only when it touches the request, and give the planner the rows that do.

Then the pre-plan `orch:graph` call (Index rebuild pause), before any planner spawn or planning.

Spawn the chosen planner tier with: the user's request verbatim; absolute repo path and branch;
absolute task dir and `plan.md` path; the tier and one-line reason for the header; anything relevant
from the lessons; and that it's read-only on the codebase (writes only `plan.md` or `roadmap.md`, `sketches/`,
`guides/`, `notes.md`, `status.md`, `log.md`).

**Shape.** Name no shape before the plan exists: not to the user, not in a question, not in the planner's brief.
`status.md` keeps `tbd (planner decides)` until the plan's `shape:` line is read. A user's request for a roadmap
goes to the planner verbatim. Every plan states `shape: single | roadmap` (first Summary line of `plan.md`, header of
`roadmap.md`); a roadmap names the test that held (the user asked, or a premise only earlier work settles; the
planner's "Choose the shape" has the two tests). A `roadmap` (or a planner
returning `need: shape_roadmap`) → read `${CLAUDE_PLUGIN_ROOT}/skills/orchestrate/PROGRAM.md` and follow it from
here. A single plan written at `fable/high` (or at a user-requested tier above `opus/high`), or whose Summary names an `undo:` artifact, gets the plan reviewer (`PROGRAM.md` §1.3) before the gate.
Journal `plan_shape`; show the shape line at the gate, and if the user overrules it, journal
`override` and send it back to the planner.

Read `plan.md` yourself and `orch plan-check <plan.md>` it (a FAIL goes back to the planner), then **present it to the user and get approval before any code is
written.** Show its Summary, every decision marked `needs user`, and the implementer tier
`TIERS.md` gives each step (one line each), and give the file path for the rest (ask in the text format, § Checkpoints and questions); if the Summary can't stand alone, send it back to the planner before the gate. If they want changes, send their feedback (the file you give `orch brief revise`'s `--extra`) to the same planner tier to append a
`## Revision N` section (resume the same planner by step 7), and return to this gate — don't rewrite the plan yourself.

Before asking: `orch set task_state=awaiting_approval --log "plan ready"`. Add one line to the question:
if they answer more than about an hour later, a fresh session (`/clear`, then "resume <repo>/<slug>") is
cheaper than replying here (the prompt cache has expired); orch-pane starts fresh by itself when a resumed big session
has gone cold; once the plan is approved it also starts the implement loop fresh by itself when this session is big (§ Fresh start, compaction or nothing).

### 5. Security check — by rule, no question

Sensitive areas: authentication/session handling; cryptography/key management; secrets/credentials;
parsing network-exposed or untrusted input; payment or PII; deserialization of untrusted data;
sandboxing/permission boundaries; dependency/supply-chain changes, or infra/deploy config carrying
credentials.

Decide it yourself once the plan is approved. The security reviewer **runs** when a plan step implements
security-bound logic (`TIERS.md`'s `boundary` signal: an authn/authz decision, crypto/key/token handling,
parsing or deserializing untrusted input, a sandbox or permission check, credential-bearing deploy
config), when the plan or its diff adds network exposure (a new listener, port, public endpoint,
CORS/origin change), when the user asks, or when `<repo-name>/policy.md` says `security: always`.
Otherwise it is **skipped** — merely touching a sensitive area isn't enough (`security: ask` asks as
before). Journal every run or skip: `orch journal auto_security areas:='["parsing untrusted input"]'
ran:=true rule=step5` (`rule`: `step5`, `late`, `request`, `policy`; a skip is `ran:=false`), and set the
row (`orch role security-reviewer pending --note "<why>"`, or `not_offered` with the reason). If the user
declines a due review, the merge goes to the user.

**Mythos security review — optional, never automatic** (`TIERS.md` § Mythos security review). It runs only after the user
accepts an offer or asks. The three automatic offer points below fire only when `orch setting get mythos_review` prints `on`
(the orch-pane checkbox "Offer Mythos security reviews", default off); off means no offer, no question and no journal line. Each
offer or request is journaled `orch journal mythos_offer trigger=<severe|program_end|init_first|request>
answer=<accepted|declined> tier=mythos/high areas:='[…]'`:
- `severe`: the rule above fires on a `boundary` step of the severe class (`TIERS.md`): offer Mythos for that diff review, recommended.
- `program_end`: a program's last milestone, before its merge: offer a whole-repository review (`orch brief security --whole-repo`).
- `init_first`: the merge that fires the init refresh (`init.md` says `refresh: pending`): the same whole-repository offer.
- `request`: the user asks ("Mythos review"): no offer, and it runs whatever the setting says; a task in progress gets it as a security round, with none you make a review-only task.

An offer is a panel question (`orch ask`, `--reversible yes`, `--blocks` the security review only), never assumed. Finish-point
offers recommend Mythos when usage is `OK` and Opus (`opus/high`) at `WARN`, `STALE` or `UNKNOWN` (no proactive Mythos under pressure). An accepted offer
makes the review due (`orch merge` reads it); a declined one changes nothing: the rule above stands. Run: `orch spawn security-reviewer --agent
orch:security-reviewer-mythos --tier mythos/high …`, then the `Agent` tool with `subagent_type: orch:security-reviewer-mythos` and no `model` or
`effort`; reuse by `SendMessage` as for any reviewer. A run that fails (no access, 404, refusal) falls back to `opus/high` on
`orch:security-reviewer`, journaled as a `judgement`, and Mythos is not offered again in this task.

### 6. Create the worktree — only now

```bash
git -C <repo> worktree add .claude/worktrees/orch-<task-slug> -b orch/<task-slug> <base-branch>
```

When `orch setting get agent_docs` prints `on`, run `orch docs link -C <worktree>` after the worktree exists (after `checkout`, for a
sparse one): it links `.agent/` and the repo's agent docs into it, and does nothing when the repo has no store entry. It links
`CLAUDE.md` and `AGENTS.md` too: Claude Code does not load the main checkout's copies in a worktree under `.claude/worktrees/`,
and instruction files that are neither tracked nor in the store do not reach a worktree.

Base = the user's current branch unless they say otherwise. Record worktree, branch, and base in
`status.md` (`orch set worktree=<path>`, before the first `orch brief`: a work, review or security brief with no worktree
recorded is refused, exit 2). If the user says "no worktree", work on a branch in the main tree and record `worktree=none`.

**Sparse checkout** when the plan's Summary says `checkout: sparse: <dirs>` (the planner's rule: a repo
of ≥ 100,000 tracked files). Cone mode; files at the repo root always come along:

```bash
git -C <repo> worktree add --no-checkout .claude/worktrees/orch-<task-slug> -b orch/<task-slug> <base-branch>
git -C <worktree> sparse-checkout set --cone <dirs>
git -C <worktree> checkout
```

Record it as `worktree=<path> (sparse: <dirs>)`. A role that needs a path outside the cone runs
`git -C <worktree> sparse-checkout add <dir>` and writes `sparse-add: <dir> — <why>` in `notes.md`; pass it
on in later briefs (`--extra`). If the final gate needs the whole tree, run `git -C <worktree>
sparse-checkout disable` first and log it. Measured on Firefox (486K files): full worktree 49 s / 4.7 GB,
sparse 1.6 s / 29 MB.

Give every subagent the **absolute worktree path** and state that it is the worktree, not the main
repo. Never pass `isolation: "worktree"` to the `Agent` tool.

### 7. Implement

**Batch adjacent small steps.** One spawn takes consecutive steps when all hold: same routed tier, at most 3
steps, sizes `S` or `M` with at most one `M`, each depending only on steps before it, and none `L`, `visual:`,
`pilot:`, `boundary`, `sensitive` or in a parallel track. Pass them together: `orch brief implement 3,4`,
`orch spawn … --steps 3,4`. A step that fails any line runs alone.

**Sequential by default:** `orch brief implement <steps>` (director: `orch brief director <step>`) writes
`briefs/…md`, that role's whole context: worktree, steps, the Decisions and revisions touching them,
findings, sketch path, checkpoint commands, matching lessons (index lines). `orch spawn`, then spawn one
implementer at the chosen tier with the **tier, escalation and tradeoff lines** (`TIERS.md` § Record
it) and the brief's absolute path — not plan sections; there is no second lessons read. Send the spawn prompt
`orch brief` printed, unchanged (§ Tier selection says how); `--extra` carries facts only. When a sketched
step completes, read the implementer's `sketch-followed` / `sketch-deviation` note in `notes.md` and
journal a `sketch` line. When a `haiku/*` spawn returns, read its `contract-check` (`orch return` prints
it) before anything else; a gap re-routes the step (`TIERS.md` § Haiku gate). A `brief-gap:` note in
`notes.md` goes into the next brief (`--extra`).

**Reuse while the cache is warm.** Every non-Haiku role is resumed under one rule; explorer, executor and graph
(`haiku/*`) never are. For the next implementer work in a milestone (a step, a batch or a fix round),
if you hold the last implementer's agent ID, first try `orch spawn implementer --reused …` at the routed tier. It
refuses, writing nothing, unless that implementer returned `done` within 55 minutes, in this milestone, at the same
tier, and the tier isn't `haiku/*`. Accepted → `SendMessage` it `orch: next work — brief <absolute path>` (the line `orch brief` printed, unchanged) instead of
spawning. Refused → spawn fresh without `--reused`. A failed send → `orch return implementer --outcome failed`,
then spawn fresh. Never reuse for a `visual:` step, a pilot, a parallel track or an escalation. Context growth is
left to autocompaction. Every `--reused` spawn, of any role, also passes `--agent-id <id>`, the agent you send to:
`orch usage wait` reads that agent's transcript.

**The planner, plan reviewer, director and init resume by the same conditions** (`orch spawn <role> --reused …`; the
brief line goes unchanged): a clerical planner revision (user feedback at the gate, a checker FAIL, a plan-reviewer
blocker) via `orch brief revise` to the same planner; plan-reviewer pass 2 and 3 via `orch brief plan-review` to the same
plan reviewer; the director's next batch's brief via `orch brief director`; init by the `orch:init` skill's own message.
An escalated revision (a different tier: `fable/high` after `need: escalate`, a roadmap revision after a broken
premise) is a fresh spawn, so a refused `--reused` costs nothing.

**Reviewers resume the same way, for a check and for security round 2 and up.** For a code-review fix-batch check, if you hold
the code reviewer's agent ID, `orch spawn code-reviewer --reused …` at the review's tier; for security round 2 or
later, `orch spawn security-reviewer --reused …`. The conditions are the implementer's (`done` within 55
minutes, this milestone, the same tier, not `haiku/*`). Accepted → `SendMessage` the brief line unchanged, as above.
Refused → spawn fresh without `--reused`: for a check, a fresh reviewer on the same `--check` brief at the review's
tier. A failed send → `orch return <role> --outcome failed`, then spawn fresh. Never for a real code round (its
brief prints no resume line) and never for security round 1. The implementer is resumed (`--reused`, as above) when
`orch brief fix` prints `cycle route: stay`; when it prints `climb` the tier changes, `--reused` refuses and it is a
fresh spawn. The reviewer is resumed either way.

**Parallel only when `plan.md` explicitly declares disjoint file sets.** Then each part gets its own
branch and worktree off the task branch (own brief and row, `implementer:<part>`):
`git -C <repo> worktree add .claude/worktrees/orch-<slug>-<part> -b orch/<slug>--<part> orch/<slug>`
(sparse task: the same three commands as step 6, same cone).
You merge the part-branches into `orch/<task-slug>` yourself **before** review, then remove each
part worktree and delete its branch. Log each part-branch, merge, and removal.

**Visual steps and pilots:** a step with `visual:` or `pilot:` → read `${CLAUDE_PLUGIN_ROOT}/skills/orchestrate/VISUAL.md` first and follow it.

**Shared devices** (a GUI VM, a phone, a test board other sessions may use): before briefing work on
one, run a control-checked idle probe (known processes found, open remote connections, recent writes).
Brief the role to re-probe right before driving it, stop on any foreign activity, and never touch a
window it didn't open.

**Blockers:** an implementer that finds a plan assumption invalid stops — that's its contract. Work
the escalation ladder; if the plan itself must change, re-invoke the planner (`orch brief revise`; `opus/high`; `fable/high` only if the revision reopens a design decision that
passes § Tier selection (3)) to append a revision. Never tell an implementer to
"just work around it".

### 8. Review

Review where it can find something that matters, not by reflex. Skip it only when the user agreed
at the plan gate that it adds nothing (throwaway mockup or prototype, docs only, output already gated
by checks) — never in a sensitive area or on code that ships. Record `code-reviewer: skipped (<reason>)`
in `status.md` (row `skipped`) and journal an `override` whose `what` says "review skipped: <reason>"
(`orch merge` needs both); then go to step 10.

`orch brief review` writes the code reviewer's brief (worktree, the range pinned to the tip's sha — round 1
`<base>...orch/<task-slug>`, from round 2 `<last reviewed sha>..<tip>` — and the exact `orch diff --range <range>`
command to read it with, the plan's steps, decisions and revisions, the `orch write review` command with the next
finding id, and the absolute `review.md` path). It refuses (exit 2) while the
worktree has uncommitted changes: the range sees only commits. Spawn
`orch:code-reviewer` with the spawn prompt `orch brief` printed, unchanged. If step 5 said it runs, `orch brief security` and spawn
`orch:security-reviewer` the same way, with `security-review.md` and the security-ledger path (in its `--extra` file). The two
may run concurrently.

**Gate alongside review.** In the same turn, start `orch:executor` in the background on the plan's Verification
commands at the same tip (pass the Final gate's `lane <name>:` lines as written, so `orch:executor` runs the lanes together); it reads the tree and changes nothing. A failure is a finding: route it with the
review's findings (step 9). The gate starts beside a **real review round** (round 1, a fresh round N+1, a round
for a tip that moved after a pass), and after a **fix batch** at the tip where its check (or a security re-review)
leaves nothing open, never beside that check: a check that opens more fixes moves the tip and the run
is wasted. When that passing check owes a fresh round N+1 (a blocker chain), the gate runs beside that round. A
docs-only commit (§ Review loops) carries the last passing gate and starts none. The pass that
stands at the final tip is step 10's gate, so it doesn't run again. With review skipped, the gate runs at step 10.
When a scan's pass means "nothing found" (a denylist, a grep, a leak scan), brief the executor with one known positive
input too (a line or file that must hit) and count the result only if that one hits; "no hits" from an unchecked scan is
not a pass.

After each reviewer returns, journal the round — the sha comes from that round's brief, the
counts are findings still **open after** the round, `verdict` is `pass` only at 0 blockers and 0
should-fix (security: and 0 nits, parked `fix: optional` lows not counted):
`orch journal review_round reviewer=code round:=1 blockers:=0 should_fix:=0 nits:=0 verdict=pass`.
A fix-batch check (step 9) is journaled the same way with `check:=true`, `cycle:=K` and the round it belongs to.
`orch findings --open --counts` describes `review.md` (it is a reader, never the verdict): journal the round from its
`open:` numbers only when `severity-unknown` (both groups), `status-unknown` and `unparsed` are 0 and the `open:` numbers
equal the reviewer's `open after this round` line (parked findings aside); otherwise read `review.md` and count it
yourself. `pre-existing:` findings are not routed (step 9), are not in the journal counts and go to the digest.

### 9. Fix, check, re-review — caps in § Review loops

1. Route findings to an implementer as concrete fixes (`orch brief fix <round> --findings F1,F2`, with `--tier`, `--escalation` and `--tradeoff`, and send the
   spawn prompt it printed, unchanged; `S<n>` for security findings), at the tier `TIERS.md` § Fix rounds gives
   (`sonnet/high` whoever wrote the code, unless the fix itself carries an Opus signal; an exact-edit list may go to Haiku; a
   class raised again in round 2 moves up a rung; cycles 2 and 3 of one round follow the cycle route `orch brief fix` prints, `TIERS.md` § Fix rounds). **One
   review's blockers and should-fix go in one batch** — one brief, one spawn. When a finding is one instance of a class
   (state reset, validation, cleanup), name the whole class and the invariant the fix must keep, in
   the implementer's brief (`--extra`) and the reviewer's check or re-review scope. Code-review findings that are `nit`
   ride along in a batch that has a blocker or should-fix and never start or extend a round or a cycle; alone they are
   parked (`orch follow-up "<text>" --finding F<n> --severity nit`) or go to the digest (step 10), and `orch brief fix`
   refuses (exit 2) a list of only nits or only `fix: optional` security lows unless the user asked for those fixes
   (`--user-asked`). `origin: pre-existing` findings are not routed and go to the digest. Security findings are always
   routed, except the `fix: optional` low (§ Review loops). If an open item is one no implementer can act on (a live
   check, a user decision), park it with `orch ask`; do not re-route it. The implementer commits every fix before it returns (one commit per
   finding, or per batch of one class). It writes each resolution with `orch finding resolve <id>`; a gate failure no
   reviewer raised may be recorded with `orch finding add` (severity, file, summary) so `orch brief fix --findings` carries it.
2. **Code review: check the fix batch, cycle by cycle.** After a review (or a check) with something open and its batch
   committed, `orch brief review --check` (with `--tier`, `--escalation` and `--tradeoff`, spawn prompt unchanged)
   briefs the same `orch:code-reviewer` (step 7) on the fix commits only, the range from the previous line's sha
   to the tip, and names the closed findings (resolved, or disputed and ruled on) so it doesn't re-raise them.
   The reviewer appends a `## Check of round N` section to `review.md` (`## Check K of round N` from cycle 2).
   Journal it with `check:=true` and `cycle:=K`, the counts open after the check
   (`orch journal review_round reviewer=code round:=N check:=true cycle:=1 blockers:=0 should_fix:=0 nits:=0 verdict=pass`;
   at check 3 with only should-fix open, park first and journal the parked findings as not counted). A docs-only
   commit after a passed review or check takes the same check (§ Review loops, docs-only exception)
   and handle its outcomes as § Review loops says: another cycle, the fresh round after a blocker chain, or the cap.
   A reviewer who names a broader concern gets the wider scope from you (`--range`). No gate runs beside the check:
   it starts when the check leaves nothing open (step 8).
3. **Security review: re-review.** Re-review only the touched files, unless the reviewer named a broader concern.
   Name the closed findings in the brief; the reviewer doesn't re-raise them. After commits, brief round N+1
   (`orch brief security`) and resume the same reviewer for it (step 7); a refused or failed resume is a fresh
   spawn on that brief. There is no tier climb and no check chain for security; a parked `fix: optional` low is not re-reviewed.
4. **A new round** (the fresh round after a blocker chain's passed check, round N+1 after the user's answer at the
   cycle stop, any routed security finding, or a commit landing after a review or check passed, § Review loops): after
   the batch is committed, brief round N+1 (`orch brief review`; `orch brief security` for security); never re-brief round
   N — it refuses. A check never takes a round number of its own, so the next real round is N+1 whether or not checks
   came between.
5. Increment `review_round` in `status.md` for each real round, never for a check; log it
   (`orch set review_round=<n>/3 --log "<round n>"`); the brief numbers its round from the journal, so `review_round` is a display field set after the brief.

After cycle 3 of a round with a blocker still open, **stop**: the cycle cap is never raised and you spend no pass of your own on it. Park a question (`orch ask`) whose options name the disputed or stuck finding; Fable happens only if the user picks it there. Once the user has answered (`orch answer`), `orch brief review` briefs round N+1 over the open blocker (§ Review loops, at the cap).

After round 3 with a blocker (or a routed security finding) still open, **stop** — no fourth round at the same tier. The same
stop applies when a commit awaits review after round 3 (§ Review loops, the tip-moved case) and when a fresh round is due after round 3 (a blocker chain that passed in round 3; in lite the round cap is `LITE.md`'s switch to standard): no round 4 without the
raising rule, so raise the cap (Opus level or higher, journal `override`) or park a question (`orch ask`). If the open
findings share a category (concurrency, one algorithm, one bug class), escalate the implementer tier
for one fresh pass with the accumulated findings as its brief. If they're genuinely disputed,
summarize the disagreement and hand it to the user. A cap raised under § Review loops moves this stop to the new
number. Consider each resolved finding against the critical-only lessons bar.

### 10. Merge — automatic when clean

First re-check sensitivity against what was **actually** built: diff the real touched-file list
against the step 5 list. If it reaches a sensitive area the plan didn't declare, with no question to the
user: journal `auto_security ran:=true rule=late areas:='[…]'`, set the security-reviewer row to `pending`,
and spawn the reviewer (`orch brief security`); say in the digest why it came up late. The merge waits for
its pass. (A user request is `rule=request`, policy `always` is `rule=policy`.)

If the repo has rules about user-facing output, grep the **built artefact** for the forbidden
strings yourself before this gate — a green report checked the source. When you brief anyone to
embed a whole file, say where it must and must not land.

**Finish-point Mythos offers** (`program_end`, `init_first`; only when `orch setting get mythos_review` prints `on`) are asked once code review has passed and before the final gate, so an accepted
whole-repository review is a security round on the task branch: its findings are fixed through step 9 before the merge, and
`orch merge` waits for a clean round at the tip.

When review passes (no routed finding still open):

1. Journal the final gate — the plan's Verification commands (its `lane <name>:` lines as written), once, via `orch:executor`, passed at the
   task-branch tip. Step 8's run counts when no commit followed it; any later commit means running it again, unless every
   commit since is docs-only (`orch merge` accepts the gate at that ancestor):
   `orch journal final_gate verdict=pass sha=<tip> command="<gate command>"`.
2. `orch merge --recheck-ok` checks its conditions in code and fails closed (`--check` lists them: the
   repo's `merge` policy, the gate and reviews pinned to the tip's sha (the gate and the security pass may sit at an ancestor across docs-only commits), the security rule, a roadmap `you`
   cell, a clean main checkout on the base branch, base contained in the tip), then runs `git merge
   --no-ff`, cleans up (step 11) and journals `auto_merge` with a revert command. **It never pushes.**
   While `orch project-agents gate --json` reads `auto` or `offer`, `orch merge` also needs a clear clash check: run
   `orch project-agents check ask <repo> --for merge --branch orch/<slug> --json`; on `clear` pass `--clash-check <id>`; on
   `open` end your turn until its `check-result` arrives; on `clash` ask the user with the facts, and override only on
   their word (`check override <id>` shows them a dialog). The same holds for the hand `git merge --no-ff` after an exit 2:
   when the failed row is `clash check`, the hand merge also needs that clear or overridden check.
   - exit 0: merged. Notify (sha and revert command); nits and `origin: pre-existing` findings go in the digest as follow-ups, beside the should-fix findings parked in `follow-ups.md` (`orch end` lists them).
   - exit 2: a condition failed (all listed), nothing changed. Summarize for the user: files touched, what
     changed, what reviewers found and how it was resolved, nits and pre-existing findings
     separately. **Ask explicitly before merging**; nits the user wants fixed go to step 9 (`orch brief fix --user-asked`). On confirmation: (when `clash check` failed, the rule above first) `git merge --no-ff orch/<task-slug>` —
     never fast-forward, even on "just merge" — verify it landed, then step 11 by hand.
   - exit 3: a merge commit exists — read the message (sha, revert command); don't merge again.
   - exit 1: nothing was written (repo or status problem): fix it and rerun.

### 11. Cleanup — only after a confirmed, successful merge

`orch merge` does this on exit 0 (`worktree remove` without `--force`, `branch -d`). After a manual merge:

```bash
git -C <repo> worktree remove .claude/worktrees/orch-<task-slug>
git -C <repo> branch -d orch/<task-slug>     # -d, never -D: a refusal means the merge didn't land
git -C <repo> worktree list                  # confirm no orch-<task-slug>* remain
```

Keep the task directory — it's the record.

**Init refresh.** After this merge, if `~/.claude/orch-data/tasks/<repo-name>/init.md` says `refresh: pending`, run the `orch:init` skill's mode `refresh` once (a proposal the user approves, one commit), then it reads `refresh: done`; if the user skips it, the session sets `refresh: skipped` and it is not offered again (only `pending` fires). In program mode this runs after the first milestone's merge (`PROGRAM.md` §2).

**Every task end — merged, declined, failed merge, abandoned, or handed to the user — gets a
`task_end` journal line and a `retro.md`**, before you report back: write `retro.md`, then
`orch end <outcome>` (`merged | declined | failed_merge | abandoned | handed_to_user`) journals it, sets the
final `task_state` and prints the digest (merges, assumed decisions, open questions, security runs and
skips, tokens). Paste it into retro.md's Digest section, show it to the user, and notify.

If the user declines the merge or it fails: change nothing, and tell them the absolute paths of the
worktree and task directory plus the branch name.

## What not to do

- Let auto-memory decide anything in a task (tier, mode, escalation, skipping a step or a question, scope); spawn above a
  role's default tier without `--basis`; pass `--via pane`; choose a basis token that does not describe the route.
- Create the worktree before plan approval; merge outside `orch merge` without the user's explicit
  confirmation, fast-forward, or push; delete a worktree or branch before a confirmed merge.
- Run or skip the security reviewer outside the step 5 rule, or without journaling it.
- Hand-edit `status.md` or `journal.jsonl` while `orch` works; give a role the whole plan when a brief exists.
- Run implementers in parallel without `plan.md` declaring disjoint file sets; exceed a review-loop cap (§ Review loops: 3 code
  or security rounds at the same tier) without its raising rule; rely on live messaging for anything that must survive a crash.
- Have a planner implement steps: every plan goes to fresh implementers.
- `orch return` a role whose last notice says it is waiting on its own background work, before a CHECKIN says to.
- Spawn without the pre-flight (`orch spawn`); treat `STALE`/`UNKNOWN` as safe; let a subagent run
  past `STOP`; poll usage on a timer while a wait is armed; arm `usage-watch.sh`; leave a `Monitor` armed past
  its subagent, or run one as a keep-alive (`sleep N; echo tick`) instead of a filter on a real process or log; claim a crash will auto-resume.
- Let a role spawn anything but `orch:explorer`/`orch:executor` (the planner and you also `orch:graph`), or guess inside a sensitive area.
- Assert what could have been verified; go to the user before trying rungs 1 and 2.
- Let a subagent write a lesson; edit `LESSONS.md` by hand (it is generated: `orch lessons add`); log non-critical findings
  as lessons or a one-task directive as one; leave a behaviour-changing lesson unpromoted.
- Start a non-planner role at Fable without one of the four reasons in `TIERS.md` § Fable outside planning; escalate a
  planner past `fable/high`, or to it for size, "complex" or momentum, without the user's request; run a tier `TIERS.md` § Tier table doesn't list for the role without the user's request;
  give Haiku a step that fails its gate.
- Make a choice without journalling its real reason at the time; end a task without `retro.md`;
  treat a sketch as binding, or a sketch deviation as a review finding.
- Run lite mode on an ineligible task without the user forcing it; skip its plan gate or review;
  run a lite task past 2 fix rounds without switching to standard.
- Write product code yourself in interactive mode beyond *Direct edits*, or continue yourself as the implementer.
