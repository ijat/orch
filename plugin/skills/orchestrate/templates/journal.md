# `journal.jsonl` — schema

One JSON object per line, append-only, **written only by the orchestrator**. It records what the
workflow decided and why, in a form `orch-stats.sh` can aggregate across tasks.
`log.md` stays the human-readable narrative; this is for analysis. The append method is
`orch journal <kind> k=v k:=json [--set F=V] [--log TEXT]` (it validates, fills `ts`, `repo`, `task`,
and for programs `milestone`; `review_round` and `final_gate` take `sha` as below). Hand append with the
heredoc at the end is the fallback.

Every line has `ts` (UTC, `date -u +%Y-%m-%dT%H:%MZ`), `repo`, `task`, `kind`. Kinds marked
**choice** also require `reason` (one sentence, the real one) and `alternatives` (array of what
else was considered; may be `[]`). Unknown values are `null` — never omitted, never guessed.

| kind | when | extra fields |
|---|---|---|
| `task_start` | task dir created (`orch init --why` adds `route_reason`; `--from-direct` adds `from: direct`; both only when given) | `mode` (standard/lite; old tasks may read interactive), `request` (≤ 1 line) |
| `tier_choice` **choice** | before each planner/implementer/director spawn, and any non-default reviewer | `role`, `tier` (`<model>/<effort>`), `tradeoff` (≤ 1 line, see `TIERS.md`) |
| `spawn` | each subagent spawn, or next work sent to a reused implementer (those lines add reused: true; `agent_id` when `--agent-id` was given: the subagent id a `--reused` send goes to; `orch spawn` adds head=<sha> when status.md `worktree` is a git worktree; it adds session=<id> (`CLAUDE_CODE_SESSION_ID`) when the variable is set, so `orch resume` can tell a role another session spawned; it adds basis=<text> when `--basis` was given: the reason a tier above the role's default (or effort `max`) was allowed, as in the prompt's `basis:` line, clipped to 300 characters; it adds brief_mtime=<epoch seconds of the newest brief of the role's kinds> when the fresh-brief check ran, and no_brief=<why> when `--no-brief` skipped the fresh-brief check of an implementer, code-reviewer, security-reviewer or director spawn; it adds live_writer=<array of evidence strings> when its live-writer check found an earlier implementer pass still active) | `role`, `agent`, `tier`, `steps` (array or null), `usage_5h`, `usage_7d` |
| `return` | each subagent returns | `role`, `agent`, `outcome` (done/blocked/failed/stopped), `tokens`, `tool_uses`, `duration_ms` (from the completion notice if it reports them, else null) |
| `escalation` **choice** | a tier is raised | `role`, `from`, `to`, `trigger` (plan_flag/plan_shape/planner_escalate/review_pattern/prior_tier_failed/blocker/user), `tradeoff` |
| `blocker` | a role returns blocked | `role`, `need` (≤ 1 line), `rung` (1/2/3 — where it got resolved), `resolved_by` |
| `security_offer` | old lines; new tasks only when `policy.md` says `security: ask` and the user was asked | `areas` (array), `answer` (accepted/declined/not_offered), `late` (bool) |
| `mythos_offer` | each offer of a Mythos security review (`REVIEW.md` § Mythos security review and step 10) and the user's answer | `trigger` (severe/program_end/init_first/request), `answer` (accepted/declined), `tier`, `areas` (array) |
| `review_round` | each reviewer return | `round`, `reviewer`, `blockers`, `should_fix`, `nits`, `verdict`, `sha` |
| `follow_up` | `orch follow-up` parked a should-fix, nit or optional security low in the repo's `follow-ups.md` | `finding`, `severity` (should-fix/nit; low for a security finding marked `fix: optional`), `file`, `text` |
| `gate` | plan or merge approval | `gate` (plan/roadmap/merge/pilot), `outcome` (approved/revised/declined) |
| `plan_revision` | a revision appended | `n`, `trigger` (blocker/user/review) |
| `sketch` | a sketched step finishes | `step`, `followed` (full/partial/no), `sketch_wrong` (bool), `escalated` (bool) |
| `interrupt` | the user stopped the session's turn; written by the `Interrupt` hook (`orch hook interrupt`) on the task whose `driver_session` is that session, not by the orchestrator | `source`, `reason`, `via`, `prompt_id` (the hook's own values; null when it gave none) |
| `pause` / `resume` | usage pause and resume; a pause the user asked for is `pause reason=user` | `usage_5h`, `reason` (user; absent = a usage pause) |
| `checkin` | each check-in on a silent role (dispatch step 5) | `role`, `silent_min`, `verdict` (ok/looping), `action` (continue/messaged/stopped); the CHECKIN line may carry one of these (`final=done`, `final=blocked` or `final=failed`: a final row, no return; `final=finished`: harness notice, no return; `final=job-ended` with `agent=<id>`: the role slept through a notice about its own job; `progress=commits`, `progress=log`, `progress=files`, `progress=none`, `progress=unknown`, `progress=waiting` or `progress=hung`) |
| `pilot` | a pilot batch returns | `step`, `items`, `tokens`, `rounds`, `est_rest_tokens`, `answer` (continue/retier/hold) |
| `override` | the user overrides a default | `what` |
| `direct_edit` | direct-edit allowance used | `what` |
| `lesson` | lesson file written (`orch lessons add`) or promoted (`orch lessons promote`) | `file` (the lesson file's path), `title`, `promoted_to` (or null) |
| `cite` | a lesson line, or a line about older work (a bug, a decision, a task), changed what a role did, recorded by `orch cite <id> --for "<what it changed>"` (any role; the guard's allowed `basis: lesson` spawns count as citations too but are not journaled) | `ref` (the lesson id, or `map/<project>/<slug>[/<mNN-name>][/<id>]`), `for` (what it changed), `role` |
| `mode_switch` | lite task (or an old interactive one) moved to standard | `from`, `to`, `reason` (scope_exceeded/ineligible/review_rounds/user), `phase` (plan/implement/review) |
| `judgement` **choice** | any other non-obvious decision you made | `decision`, `confidence` (low/medium/high) |
| `task_end` | task ends, any outcome | `outcome` (merged/declined/failed_merge/abandoned/handed_to_user), `rounds` |
| `plan_shape` **choice** | every planner return | `shape` (single/roadmap), `criteria` (array of the planner's test numbers hit: 1 the user asked for a roadmap, 2 a premise only earlier work settles; empty for a single plan), `tier`, `overridden` (bool) |
| `checker` | each `orch-program-check.py` run | `fails`, `warns`, `verdict` (OK/FAIL) |
| `plan_review` | each plan-reviewer return | `round`, `blockers`, `should`, `notes`, `verdict` |
| `milestone_plan` | roadmap approved, and after each approved revision | `revision`, `rows` (array of objects, one per table row, keys as the table header) |
| `milestone_start` / `milestone_end` | each milestone | `milestone`; end adds `outcome` (done/blocked/abandoned), `tiers` (array actually used), `rounds` |
| `review_point` | each review point passes or stops | `milestone`, `span` (array of milestones), `rounds`, `blockers`, `should_fix`, `nits`, `late` (findings caused in a milestone before the span's first) |
| `merge_point` | each merge to base | `milestone`, `sha`, `backmerge` (the back-merge commit on the task branch, or null), `tree_equal` (bool; null when there was no back-merge) |
| `replan` | each re-plan check | `milestone`, `changed` (array of row numbers, `[]` if none), `why` |
| `checkpoint` | a parked-question checkpoint | `questions` (open count), `asked` (bool) |
| `fresh_decision` | `orch fresh decide` recorded the agent's decision on a fresh-start marker (a task boundary or a checkpoint); also `reread_tokens` (the estimated re-read of the `saved` files plus the seed, null for compact and keep) and `keep` (compact only) | `boundary` (started/approved/milestone-end/ended/checkpoint), `action` (clear/clear-cold/compact/keep), `reason`, `saved` (array of paths), `tokens` (the session's size then, or null) |
| `auto_merge` | `orch merge` merged the task branch | `sha`, `base`, `branch`, `revert` (the command that undoes it) |
| `auto_security` | every other security run or skip (the step 5 rule, a late finding, a user request, policy `always`) | `areas` (array), `ran` (bool), `rule` (step5/late/request/policy) |
| `assumed_decision` | a reversible question was assumed instead of asked | `decision`, `reversible` (bool), `role`, `question` |
| `final_gate` | the final-gate commands ran | `verdict`, `sha` (commit the gate ran on), `command` |
| `continue_gate` | retired 2026-11-04; old journals only | `decision` (continue/split), `agent_id`, `ctx`, `ctx_src` (transcript/notice/none), `planner_tier`, `routed` (array of `"<step>=<tier>"`), `steps`, `reasons` (array of failed condition codes), `plan_says` |

`review_round` counts are the findings still open **after** the round; a fix-batch check is a `review_round` line with `check:=true` (an extra key, not a table field, so ordinary lines stay free of it) and `cycle` (1 to 3, the fix-and-check cycle; a line without it reads as 1): it keeps its round's number and binds to `briefs/review-code-r<N>-check.md` (`-check-<K>.md` for cycle K >= 2), never starts a round, and counts as the latest code review line for `orch merge` (which refuses a blocker chain ending on a check: the fresh round must follow) and for the next `orch brief review` range. `verdict` is `pass` only at 0 blockers and 0 should-fix (security: and 0 nits).

A `final_gate` line with `verdict=base_red` (the gate fails, and every failure is also red on the current base tip) carries extra keys, not table fields: `base_sha` (the base commit the failing checks were re-run on; stored in full), `failures` and `base_failures` (written with `:=`: non-empty JSON arrays of `"<repo path>: <test or check name>"` strings). `orch journal` refuses the line otherwise. `orch merge` accepts it only when `base_sha` is the current base tip, every `failures` entry is also in `base_failures`, and each path exists on the base tip and is unchanged on the task branch; any other case refuses as for `fail`.

Types — `orch journal` coerces and checks these (`k=v` is coerced; `k:=json` must match or be `null`).
A field not listed is a string, or free JSON when written with `:=`:

- integer: `review_round.{round,blockers,should_fix,nits,cycle}`, `plan_review.{round,blockers,should,notes}`, `return.{tokens,tool_uses,duration_ms}`, `spawn.{usage_5h,usage_7d}`, `pause.usage_5h`, `resume.usage_5h`, `blocker.rung`, `task_end.rounds`, `checker.{fails,warns}`, `checkin.silent_min`, `pilot.{items,tokens,rounds,est_rest_tokens}`, `plan_revision.n`, `milestone_plan.revision`, `milestone_end.rounds`, `review_point.{rounds,blockers,should_fix,nits,late}`, `checkpoint.questions`, `fresh_decision.tokens`, `continue_gate.ctx`, `*.milestone`
- boolean: `security_offer.late`, `sketch.{sketch_wrong,escalated}`, `plan_shape.overridden`, `checkpoint.asked`, `auto_security.ran`, `assumed_decision.reversible`, `merge_point.tree_equal`
- array: `*.alternatives`, `spawn.steps`, `security_offer.areas`, `mythos_offer.areas`, `auto_security.areas`, `plan_shape.criteria`, `replan.changed`, `review_point.span`, `fresh_decision.saved`, `milestone_end.tiers`, `milestone_plan.rows`, `continue_gate.{steps,routed,reasons}`

- enum: `mythos_offer.trigger={severe,program_end,init_first,request}`, `mythos_offer.answer={accepted,declined}`, `milestone_end.outcome={done,blocked,abandoned}` (any other value is refused; null stays allowed)

In a program, every other line also carries `milestone` (number, or null before the first one).

Example:

```json
{"ts":"2026-09-26T10:02Z","repo":"myapp","task":"add-login","kind":"tier_choice","role":"implementer","agent":"orch:implementer","tier":"sonnet/high","reason":"plan flags no concurrency or algorithmic risk; steps are UI wiring","alternatives":["opus/medium"],"tradeoff":"default: no factor pushes up or down"}
```

Fallback — when `orch` is unavailable, append through a quoted heredoc (so the shell can't expand
anything inside the JSON), then validate the whole file (a hand-appended `review_round` line only passes
`orch merge` if the round's review brief exists with the same sha):

```bash
cat >> "$d/journal.jsonl" <<'JSON'
{"ts":"…","repo":"…","task":"…","kind":"…"}
JSON
jq -c . "$d/journal.jsonl" >/dev/null || echo "journal.jsonl invalid — fix it before continuing"
```
