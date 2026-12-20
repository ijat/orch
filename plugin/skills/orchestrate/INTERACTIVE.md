# Interactive mode

Read this when the task's mode is interactive. Everything in `SKILL.md` applies except where this file says otherwise.

**You** are the planner as well as the orchestrator: the user talks to you while the plan takes shape,
and implementers, reviewers and the merge run exactly as in standard mode. Use it when the user picks
"interactive mode" / "orchestrate interactive" / "plan it with me". Any size of task; a roadmap only when the user asks for one or later work cannot be planned until earlier work's real result exists (the planner's "Choose the shape" has the two tests). Draft the steps first; name no shape before the plan exists.

**The boundary is the point of the mode: you never write product code.** Not while planning, not after
the gate, not in fix rounds. Your writes are the task directory (the planner's files plus your
bookkeeping); every code change goes to an `orch:implementer` (steps 7 and 9). *Direct edits* still
applies after the gate and nowhere else.

**Memory and basis.** The same holds for you as the planner: auto-memory decides nothing (SKILL.md § What decides, and the basis line), and every spawn you make above a role's default tier, or at effort `max`, carries `--basis`.

**Tier.** You plan at the session's own model and effort (write `unknown` for an effort you can't
see); never switch your own. Advisory only: the user's session model is the planner tier, whatever it is. If
**Tier selection** (2) or (3) applies while you plan (a roadmap, or forks with an expensive-to-undo artifact),
say once that it calls for `fable/high` and let the user pick — restart the session at it, switch to standard mode
(a spawned planner at `fable/high`), or go on here. Their choice always proceeds, journaled `override` with their
reason; never block. Record
`planner_tier=session <model>/<effort>` and a `tier_choice` (`role=planner`, `tradeoff`
`interactive: session plans`).

**Flow** — the standard procedure with these differences:

- **Step 3:** `orch init … --mode interactive`. `orch init` marks the task-start boundary: when this session is big, its `next:` line
  asks you whether to start it fresh (SKILL.md § Fresh start, compaction or nothing), which would drop the design talk so far. Before
  `orch init`, put what matters from it in `--request`, or in `notes.md` once the task directory exists, and follow a `next:`
  line from `orch init` only after that is on disk.
- **Step 4:** after the pre-plan `orch:graph` call, you do the planner's job. Read `../../agents/planner.md` once and follow it as
  the planner, except: the user's conversation is your brief; a question it
  would return `blocked` with goes straight to the user after rungs 1–2 of the escalation ladder;
  `need: shape_roadmap` or `need: escalate` below `fable/high` → say once and continue on the user's choice
  (standard mode at `fable/high` if they pick it). Its **Your context is the cost** rules bind you harder than a
  planner: your context also carries the implement and review loop. Talk the design through with the
  user before writing; until the first gate, edit the draft freely; after it, revisions are
  `## Revision N` sections you append yourself. The gate itself, `orch plan-check`, the plan
  reviewer (roadmaps, plans written at `fable/high`, plans whose Summary names an `undo:` artifact) and the approval are unchanged.
- **At the gate**, add one line: the implement/review loop is cheaper in a fresh session (`/clear`,
  then "resume <repo>/<slug>") since this one carries the whole planning conversation; staying keeps
  it at hand; orch-pane starts fresh by itself when a resumed big session has gone cold; after approval, when this one is big, you are asked to decide (`orch fresh decide`; the planning talk is in `plan.md` and `notes.md` by then, so a `clear` or `clear-cold` fits). Their choice. A resumed session stays in interactive mode and under the same boundary.
- **Program mode:** you write `roadmap.md`; milestone `plan.md`s are spawned per `PROGRAM.md` unless
  the user asks you to write one.
- **Later plan revisions** (an implementer's `plan_flag`, a blocker, user feedback): you append them.
  A plan whose own design kept failing escalates as in standard: spawn an `orch:planner` at `fable/high`
  (`escalation: post-failure`).

**Switching to standard:** the user asks for it, or the tier check above sends it there. Journal a
`mode_switch` (`from interactive`), set `mode: standard`, and spawn the planner with your `notes.md`
and any draft `plan.md` as starting findings.
