---
name: orchestrate
description: Run a multi-agent orchestration workflow (planner → implementer → code review → security review by rule → merge) for non-trivial, multi-step engineering work. Use when the session's route for a piece of work is lite or standard (the global block's route rules decide), or when the user says "orchestrate this", "run this with subagents", "plan then implement then review" or "plan it with me" for a feature, refactor, or multi-file bugfix. State lives in per-task Markdown files (via the `orch` CLI); usage-paced; merges automatically when clean; works in a git worktree. Also has a **lite mode** (one agent plans and implements) for small, low-risk tasks — use when the route is lite or the user asks for "lite mode" / "orchestrate lite" — and **program mode** (a roadmap of milestones, `PROGRAM.md`) — use when the user asks to "plan this in milestones", "roadmap this", or resumes a multi-milestone program. Also use it when `orch current` names a task to resume after a bare "resume", "continue" or "start" at the top of a session.
---

# Orchestration mode

You are the **orchestrator**: you coordinate specialist roles, keep all shared state in Markdown
files on disk, run the work in a dedicated git worktree so nothing lands on the user's branch until
review and the final gate pass (step 10), and pace the work against the account's usage limits. Keep the model the user already
has — never switch your own.
Paths: this file and the role files name skill files by their full path under `${CLAUDE_PLUGIN_ROOT}/skills/`; in this skill's other files (`PROGRAM.md`, `TIERS.md`, `LITE.md`, `VISUAL.md`, `REVIEW.md`, `CHECKIN.md`, `LESSON-WRITING.md`, `templates/`) a relative path is relative to this skill's directory, `${CLAUDE_PLUGIN_ROOT}/skills/orchestrate/`.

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
as `<model>/<effort>`, e.g. `opus/high`. Models: `haiku | sonnet | opus | fable` (aliases, never pinned IDs, so roles track the newest model — see `TIERS.md`); the one pinned ID is Mythos, in the rendered agent `orch:security-reviewer-mythos` (step 5). Efforts:
`low | medium | high | xhigh | max` (a level a model doesn't support falls back to the highest one
below it). No role runs at `max` unless the user asks for it: the tier guard refuses it without a `user` basis (`TIERS.md` § Tier table).

| Role | `subagent_type` | Default tier | Escalation ladder |
|---|---|---|---|
| Planner | `orch:planner` | `opus/high` | → `fable/high` only by § Tier selection (user, roadmap, planner flag, design failure); above it, the user |
| Implementer | `orch:implementer` | `sonnet/high` | → `opus/high` → `fable/high`, then a planner revision or the user (`opus/medium` is the first route for Opus signals; the ladder reaches Fable after a failed `opus/high` pass or at fix-and-check cycle 3; otherwise `TIERS.md` § Fable outside planning); `haiku/medium` for gated steps (`TIERS.md`) |
| Code reviewer | `orch:code-reviewer` | `opus/high` | — |
| Security reviewer | `orch:security-reviewer` | `opus/high` | — **by rule** (step 5) or on request; every run or skip journaled. `orch:security-reviewer-mythos` (`mythos/high`) only after the user accepts a Mythos offer or asks (step 5) |
| Plan reviewer | `orch:plan-reviewer` | `sonnet/high` | — roadmaps, plans written at `fable/high` and plans whose Summary names an `undo:` artifact only (`PROGRAM.md` §1) |
| Director | `orch:director` | `opus/high` | → `fable/high` after the user reverses an accepted verdict — plan steps marked `visual:` only (step 7) |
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

**Every spawn above its role's default tier, and every spawn at effort `max`, carries a basis**: pass `--basis "<text>"` to `orch brief` (it prints the
`basis:` line into the spawn prompt) and to `orch spawn` (it checks the form and the token table and journals the text);
send the prompt unchanged. The `orch hook tier` PreToolUse hook refuses the spawn without a valid `basis:` first line,
and for a `user` basis looks the quote up in this session. A spawn at or below the default needs none, unless its effort is `max`: a `user` basis only, on every model. The forms and the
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
`--escalation`, `--tradeoff`, and `--basis` above the role's default tier or at effort `max`) and send the spawn prompt it prints, unchanged: never a hand-written one. `--extra`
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
   --reason "<why>" --alt "<alternative>" --tradeoff "<one line>" [--basis "<text>"]` (the basis is required for a tier above the role's default, and for effort `max` on any role) runs the estimator, then writes the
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
5. **Check-in on silence** (a CHECKIN exit, or a fallback tick): read `${CLAUDE_PLUGIN_ROOT}/skills/orchestrate/CHECKIN.md` and follow it.

**Index rebuild pause.** Two triggers call `orch:graph`.

- **Pre-plan call (yours):** once before each plan, in every mode: step 4's planning (standard, lite)
  and each program milestone's detail plan. Ask it for a `pre-plan` run on the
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
- **Fix, check and round rules:** `${CLAUDE_PLUGIN_ROOT}/skills/orchestrate/REVIEW.md` § Review loops: fix, check and round rules (read it as step 8 says).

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
on when they arrive. Only session startup (an `orch current` `ask`), which predates the task, is asked as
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
- **You decide, orch-pane carries it out.** orch marks the session at the four boundaries (plan approved, milestone end, task
  end, task start: `orch set`/`journal`/`end`/`init`) and at a checkpoint (below), and when the session is big (`fresh_boundary_k`,
  default 100K tokens; `fresh_threshold_k` at a checkpoint; `fresh_boundary` `auto`, `suggest` or `off`) a command that prints a
  `next:` line (a boundary command, `orch checkpoint`, or `orch return`, which is the idle point after a busy wait) asks you for
  one recorded decision. Size alone never starts anything: with no decision orch-pane keeps the session as it is. Record it
  once, after any reply you owe the user (at `ended` the summary comes first):
  `orch fresh decide clear|clear-cold|compact|keep --reason "<why>" [--saved <files>] [--keep "<text>"]`
  - `clear`: start fresh now. `--saved` lists every file a resume must re-read (the task files, and any code the next step needs);
    orch refuses the decision unless re-reading them plus the seed costs at most half the session's tokens (it prints both
    numbers), so a clear never just moves the tokens into a re-read. Refused: never drop a file a resume would really re-read just
    to pass; drop only files it does not need (code you never read), else decide `compact` or `keep`. Then call `fresh_when_idle` (no arguments; it answers that a clear is
    decided and to end the turn, and makes sure the pane acts), end the turn and spawn nothing: orch-pane swaps
    when nothing runs, replaces the conversation by one note from orch (the old one stays resumable with `/resume`) and wakes you
    once (not after the task's end). Then run `orch resume <repo>/<slug>` and continue from its packet.
  - `clear-cold`: the same `--saved` rule, but not now. Carry on; when the user types their next prompt and the prompt cache has
    expired, orch-pane starts fresh and puts that prompt into the new conversation, with the user's messages since your decision
    quoted. A warm cache lets the prompt through and the decision stays. A cold cache never gets an agent turn or a compaction
    from this; it does not expire.
  - `compact`: for useful talk no file holds (a decision, a finding, the user's wording): write what can be written to `notes.md`
    first, and put what cannot into `--keep` (the task directory, the current step, open decisions); only that text survives. End
    the turn and spawn nothing: orch-pane compacts once, between turns, with your `--keep` text, and wakes you. Do not re-read what
    the summary already holds.
  - `keep`: carry on; the marker is closed.
  - A decision made later replaces the earlier one; `--reason` is journaled (`fresh_decision`). Setting `suggest` turns a `clear` or
    `clear-cold` into an offer to the user at the turn end (a button and a toast) and nothing else changes; a `next:` line saying so, or a pane message that
    no fresh start was needed: carry on. `fresh_when_idle` and `compact_when_idle` still answer when called, but at a `next:` line
    `orch fresh decide` is the way; a pane refusal (it says why) is not retried before the next checkpoint.
- **Never put a boundary command and `orch spawn` in one Bash call**, and never spawn later in a turn where a boundary command
  printed a `next:` line that says to end the turn (end the turn instead): a spawn is journaled before the Agent call, so ending
  the turn between them would leave a recorded agent that never ran. With no `next:` line nothing is pending: carry on and spawn
  as usual. After `clear-cold` or `keep` carry on at once; only `clear` and `compact` end the turn.
- **Inside a milestone, at a checkpoint**, and only when no subagent runs and no spawn is in flight: a big session's `orch checkpoint`
  (size at or over `fresh_threshold_k`) marks a `checkpoint` and prints the same ask. Choose by what a resume would need: everything
  is in the task files (`plan.md`, `notes.md`, `status.md`, `log.md`) → `clear` or `clear-cold`; useful talk is not yet on disk →
  write it to `notes.md` where it can be, then the same; only talk that cannot be written down → `compact`; a small session:
  nothing is printed, do nothing. With `fresh_checkpoint` `off` only `compact` and `keep` are offered. A pending `clear-cold` gets
  the ask again: a new decision replaces it, none keeps it.

Afterwards (a fresh start or a compaction) re-read the state from `orch` (`orch resume`, `orch status --json`, `status.md`,
`log.md`) and trust that, not memory. No tool, or a refusal, changes nothing: carry on as without it.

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

Inside a lite or standard task you may fix the genuinely trivial yourself (typo, stale comment, one-line doc fix, behaviour-free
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

To record, promote or audit a lesson, read `${CLAUDE_PLUGIN_ROOT}/skills/orchestrate/LESSON-WRITING.md` first.

A brief carries one index line per lesson (summary and the file's path); open the lesson file when a line applies. When a
lesson line changes what you do, run `orch cite <id> --for "<what it changed>"` (`orch lessons usage` counts these; a
brief that carries the line, or a read of the file, is not use).

## Procedure

Every spawn below follows the **Dispatch protocol**. In lite mode, read
`${CLAUDE_PLUGIN_ROOT}/skills/orchestrate/LITE.md` first and apply its differences at steps 3, 4, 5, 7 and 9.

### 1. Route

The session picks the route itself and asks no mode question. The short rules sit in the global block
(`~/.claude/CLAUDE.md`, "Orchestration mode"), so direct work never loads this file; this skill loads for lite and
standard. Routes: **direct** (the session does it), **lite** (`LITE.md`), **standard**. Never choose by the user's
effort or tone; a mode or route they name in plain words ("just do it", "plan it with me", "full review on this") wins,
and a choice is still not asked (§ What decides: auto-memory decides nothing).

- A question, diagnosis, research or status check: answer it; no route, no line.
- **standard** when the work touches a step 5 sensitive area, concurrency, a performance-sensitive algorithm, a migration or any change
  that is hard to undo, or needs a talk first (step 4: a choice only the user can make; "plan it with me" always does).
- **direct** when it is about 2 source files plus their tests, one obvious way to do it, nothing sensitive, and the relevant
  tests run. Take a quick look at the code before choosing. **lite** when it is one area of the code with one settled design and
  nothing sensitive (no file or step count). Everything else is **standard**. When unsure between two routes, the higher one.
- Say it in one line, no question: `Route: <route> (<why>)`. Before the first direct edit run `orch route direct --why "<why>"`
  (no task directory is made). Direct work has no plan gate and no separate review: test it as a change you would review.
- **Uncommitted changes.** A file whose whole uncommitted diff is this session's own direct edits counts as clean for work that is direct by the
  limits: it stays direct, the limit counts all of that uncommitted work together, and a later patch carries both. New work that is lite or
  standard from the start and changes or builds on files with this session's finished direct edits: the worktree would start without them, so ask
  whether to commit them first (recommended: only those files, before `orch init`) or carry them over as a raise does (below). If any uncommitted change in a
  needed file is not the session's, or you cannot tell: say so and ask whether to commit it first or edit on top. If the user chose
  "on top" and the work must later be raised, the patch cannot separate the edits: stop and ask, take nothing out.
- A lite or standard route is the request to orchestrate: the task runs in a git worktree by default (step 6), even if the user
  otherwise avoids worktrees.
- A managed project agent (its prompt carries `agent.md` of the project-agents skill) routes by the same rules and still follows
  a route its opener names.

**Changing the route.** The route only goes up once work has started.

- **Raise** direct to lite or standard when direct work passes the limit above, meets a sensitive area, turns out to need a talk
  (step 4; then standard), or the same fix fails twice. The session's own edits move out of the checkout into a patch.
  - `<own files>`: every path with this session's uncommitted edits that the work changes or builds on, whether unstaged, staged, new,
    deleted or renamed (both names). Edits of an earlier request in the same file go along. `<own new files>`: those of them not in `HEAD`.
    `<patch>`: `<task dir>/artifacts/<name>`, `<name>` being `direct.patch`. Only own files appear in any command, so the user's files and index stay as they are.
  - Run these in order at the repository root (`git apply` skips paths outside the current directory), and act on no `next:` line
    before the last one. Skip 5 and 10 when there are no new files: with an empty list they would touch the user's staged work.
    No own files left uncommitted: run only 2, there is no patch.
    1. `git status --porcelain --untracked-files=all`: make the two lists from it. An own file that also holds a change that is not the session's, or you cannot tell: stop and ask.
    2. `orch init <repo> <slug> … --from-direct --why "<why>"` (step 3 has the other options)
    3. `mkdir -p <task dir>/artifacts`
    4. `git reset -q -- <own files>`: unstages the session's own edits; the diff below sees only unstaged ones.
    5. `git add -N -- <own new files>`
    6. `git diff --binary -- <own files> > <patch>`: never over an existing patch, which may be the only copy; a retry skips 2 and takes `direct-2.patch` as `<name>`.
    7. `git apply -R --check <patch>`
    8. `orch log -t <repo>/<slug> "raised from direct: own edits in artifacts/<name>; files: <own files>; finished work to keep: <files or none>"`: before the edits leave, so a
       later session finds them. Keep the path relative: `orch resume` cuts the line at 140 characters.
    9. `git apply -R <patch>`
    10. `git reset -q -- <own new files>`: clears the intent-to-add entries 9 leaves as ` D`.
    11. `git status --porcelain -- <own files>`: must print nothing.
  - Any failure stops the sequence there: say so and ask. Up to 8 the edits are still complete in the checkout; from 9 on
    the patch is complete: keep it. Once the task exists, `orch log` which of the two it is.
  - Tell the user at the raise that the edits moved to `<patch>`. Name the patch path in the planner's or lite agent's spawn prompt as a
    starting point, and which of its edits are finished work the plan must keep; the plan names the path, and the implementer applies it
    in the worktree if the plan says so. A session that resumes the task from that log line does the same.
  - If the raised task ends without a merge (plan declined, abandoned), give the user the patch path and offer to apply it; never apply it
    by yourself, since the checkout may have changed and the edits may be why the task was raised.
- **Lower** only before the plan is approved: standard to lite before a planner is spawned (never after a talk), or to direct by ending the task
  `abandoned` with the reason (and the work done as direct, with `orch route direct`). After approval it never goes down.
- **Old tasks.** A task whose `status.md` says `mode: interactive` still reads. On resume it continues as standard and keeps
  an existing plan; nothing is migrated.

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
  that session stood, then carry on as a normal session: no task directory, no `orch init`, no roles and no spawn for the resume itself; new work after it is routed by step 1 (a lite or standard route is an orch task, step 3).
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
`orch init <repo-name> <task-slug> --repo-path <repo-path> --base <base> --mode <standard|lite> --why "<why this route>" --request "<request>"`
seeds `status.md` (`task_state: planning`) and `log.md`, journals `task_start`, refreshes `ACTIVE.md`.
A prompt starting `orch-pane: the user pressed "Make it an orch task"` (the pane's button on a session that is not an orch task) asks
for this now: the request is the work this conversation has been doing, ending `promoted from session <id>` (`$CLAUDE_CODE_SESSION_ID`; if it
cannot be read, `promoted from this session`: `orch init` records the id as `driver_session`); say the task name, then go on from step 4 (the
route as step 1 settles it).

### 3a. New repository — offer orch:init

Applies only when the repo is new or empty, by the `orch:init` skill's *When it runs* test (do not
restate it here). For any other repo skip this step: nothing below changes its flow, and nothing about
init is logged or journaled (only an offered-and-answered init gets `init: set up` / `init: skipped`). When it applies, read `${CLAUDE_PLUGIN_ROOT}/skills/init/SKILL.md` § Called from orchestrate step 3a.

### 4. Plan

Read both lessons indexes (`~/.claude/orch-data/tasks/LESSONS.md`, `~/.claude/orch-data/tasks/<repo-name>/LESSONS.md`)
— each independently, so a missing one can't skip the other. An index line is a summary; open the lesson file it points to when the line applies. A scope not yet migrated is still the old single file, read in full. Also read `~/.claude/orch-data/tasks/<repo-name>/follow-ups.md`
if it exists: should-fix, nit and optional-low findings earlier tasks parked (`orch follow-up`, § Review loops). They are planning
input, not work: offer one to the user only when it touches the request, and give the planner the rows that do.

**Talk first** — only when a choice is the user's alone to make (what it should do, look like or leave out; one you can
settle by reading the code is not one, and the plan's shape, tiers and other orch matters are not). "Plan it with me" means
talk first. Work that needs a talk is standard, however small: direct work is raised first (step 1), a lite task not yet approved switches
to standard (`LITE.md`). Ask before the planner is spawned, through the normal question channel (§ Panel questions), write each answer to the
task's `notes.md` as a decision (`orch append notes --as orchestrator`, heading `user decision`), and name `notes.md` in the planner's
spawn prompt as its findings. After a talk the planner is `opus/high` whatever this session's own model and effort (unless § Tier selection raises it), with
`tradeoff` `plan from recorded decisions`. No talk, no change: the plan gate, review and merge are as for any task.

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
has gone cold; once the plan is approved, a big session's `next:` line asks you whether to start the implement loop fresh (§ Fresh start, compaction or nothing).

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

**Mythos security review** (optional, never automatic): when `orch setting get mythos_review` prints `on`, or the user asks for one, read `${CLAUDE_PLUGIN_ROOT}/skills/orchestrate/REVIEW.md` § Mythos security review.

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
fresh spawn (so is cycle 3 at a capped tier after the user's answer, `TIERS.md` § Fix rounds). The reviewer is resumed either way.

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

Steps 8-11 and the fix/check rules of § Review loops are in `${CLAUDE_PLUGIN_ROOT}/skills/orchestrate/REVIEW.md`: read it on reaching this step, before you decide to skip review or run the first `orch brief review` or `orch brief security` of a task, and again after a fresh start or compaction once the task is past step 7.

### 9. Fix, check, re-review — caps in § Review loops
In `REVIEW.md` (step 8).

### 10. Merge — automatic when clean
In `REVIEW.md` (step 8).

### 11. Cleanup — only after a confirmed, successful merge
Cleanup and the init refresh are in `REVIEW.md` (step 8).

**Every task end — merged, declined, failed merge, abandoned, or handed to the user — gets a
`task_end` journal line and a `retro.md`**, before you report back: write `retro.md`, then
`orch end <outcome>` (`merged | declined | failed_merge | abandoned | handed_to_user`) journals it, sets the
final `task_state` and prints the digest (merges, assumed decisions, open questions, security runs and
skips, tokens). Paste it into retro.md's Digest section, show it to the user, and notify.

If the user declines the merge or it fails: change nothing, and tell them the absolute paths of the
worktree and task directory plus the branch name.

## What not to do

- Let auto-memory decide anything in a task (tier, mode, escalation, skipping a step or a question, scope); spawn above a
  role's default tier, or at effort `max`, without `--basis`; pass `--via pane`; choose a basis token that does not describe the route.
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
- Ask the user which route to run; write product code yourself in a lite or standard task beyond *Direct edits*, or continue yourself as the implementer.
