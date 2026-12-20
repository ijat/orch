# Choosing model × effort

Read before every planner/implementer tier choice and before overriding any other role's default.
The ladders in `SKILL.md` are the normal path; this file is how to leave them, or decide where on
them to start, with the trade-offs said out loud. Every implementer spawn (plan step, fix round,
pilot, lite task) is routed with **§ Implementer routing** below.

## The models (facts from the Claude API model pages, cached 2026-12-20; the refusal lists (Notes row, § Limitations) last checked 2026-11-04; Fable row from the pricing and model docs, 2026-11-12)

Which model each alias resolves to is read from real transcripts (`role-cost.py`), not assumed.
Keep the aliases in the agent files and spawn parameters (never pinned IDs) so each role
follows the newest model. Aliases depend on the Claude Code version: `haiku` → Haiku 5.5 needs
v2.1.293+ (confirmed on 2.1.294, 2026-10-08), and sessions on older versions got Haiku 4.5.

| alias → model | `haiku` → Haiku 5.5 | `sonnet` → Sonnet 5.5 | `opus` → Opus 5.5 | `fable` → Fable 5.2 |
|---|---|---|---|---|
| API price in / out per 1M | $0.10 / $0.50 (≤100K prompt; $0.50 / $2.50 beyond) | $2 / $10 | $4 / $20 | $8 / $40 |
| Cache read per 1M | $0.01 (≤100K prompt; $0.05 beyond) | $0.10 | $0.20 | $0.20 |
| Output cost vs Sonnet | 0.05× | 1× | 2× | 4× |
| Context / max output | 1M / 128K | 1M / 128K | 1M / 128K | 1M / 128K |
| Effort levels | low–max | low–max | low–max | low–max |
| API default effort | medium | high | **medium** | high |
| Notes | refuses in cyber, bio, frontier_llm, general_harms, with no server-side fallback | everyday coding/agent work; refuses in 5 categories (cyber, bio, frontier_llm, reasoning_extraction, general_harms) | the default model; medium ≈ Opus 5 at high on multistep coding; refuses in cyber, bio, reasoning_extraction | most capable; single turns on hard tasks can run **many minutes** (output up to 30% faster than 5.1 per the claude.dev model-choice post of 2026-11-09; not measured here) |

**Mythos 5.2** is not an alias (probes 2026-11-14; price from the claude-api skill, cached 2026-11-03): the model ID is `claude-mythos-5-2`
(`mythos`, `claude-mythos` and `claude-mythos-5` do not exist), $8 / $40 per 1M with cache read $0.20 (as Fable 5.2); Anthropic advises
starting at effort `high`. It answers on the subscription login and is a 404 when `ANTHROPIC_API_KEY` is set. The `Agent` tool's
`model` takes only `sonnet | opus | haiku | fable`, so it cannot be passed the ID; the rendered agent `orch:security-reviewer-mythos`
carries `model: claude-mythos-5-2` and `effort: high` instead (generated from the security-reviewer role's `variants:` line by
`scripts/build-agents.py`) and is spawned with no `model` or `effort`.

**Cost here is usage-limit headroom, not dollars:** this account runs on the 5h/7d limits
(`orch usage`). The API prices are the best available proxy for how hard each model draws on
them (not verified for the subscription; a pilot's `orch usage` delta is the real measure).
Long agentic runs are mostly cache reads. On recorded Sonnet implementer tokens (2026-11-04), the same
tokens cost 2.0× Sonnet at Opus prices, ~3.1× at Fable 5.2 prices (3.9× at 5.1's, where it was measured), and 0.07× at Haiku prices below 100K context
(0.36× above it). Transcripts under-record output, so the Fable ratio sits somewhat higher. Speed, measured for the implementer only (2026-10-21): Haiku is
*not* faster — `haiku/medium` took 1.3× `sonnet/high`'s wall time on small steps and about the same
on real-repo replays, `haiku/high` 1.7×; `sonnet/medium` was the fastest. Opus and Fable speed are
not measured locally.

## What effort trades

Effort sets thinking depth and total token spend within one model. Lower effort means fewer and
more consolidated tool calls, less preamble, terser output. The reference's guidance:
- `low`: simple, well-specified, mechanical work.
- `medium`: the cost-saving step down where quality holds.
- `high`: the floor for anything intelligence-sensitive.
- `xhigh`: the usual best for coding and agentic work on recent models. (For implementer spawns on
  the 5.5 models, § Implementer routing decides when it is used.)
- `max`: only when correctness matters more than cost, and only on the user's request (§ Tier table).

The current generation is recalibrated: Opus 5.5 at `medium` matches or beats Opus 5 at `high` on
multistep coding; Sonnet 5.5's starting point for agentic coding is `medium`, Haiku 5.5's is
`medium`, Fable 5.2's is `high` (platform docs: most of its gain is already there at `high`; `max` is "often for only a small gain"). At `low`, Haiku and Sonnet 5.5 may stop early or skip verifying a
change on long agentic tasks. These starting points inform § Implementer routing only; the other
roles keep the tiers in § Tier table.

Two consequences:
- **Try a stronger model at lower effort before a weaker model at higher effort.** On the newest
  models, low effort often matches the previous generation at high.
- **Judge cost per finished task, not per spawn.** A cheap pass that fails review and needs a second
  round has already cost more than one stronger pass.

## The factors

Weigh these for every non-default choice:

- **User caps come first.** If the user limits tiers ("no Opus", "Sonnet only", "no Fable this
  week"), that is a hard ceiling above every factor below. Log it once as an `override` journal
  event. Then escalate *within* the cap by raising effort: e.g. with Opus banned, planners and
  reviewers run at `sonnet/xhigh`, and the implementer follows § Implementer routing →
  Caps and pressure. The tier table's Never and default-only cells yield to a cap (§ Tier table). If the cap stops a needed escalation (the work keeps failing at the capped
  ceiling), tell the user what the cap is costing; don't quietly break it.

- **Quality:** how bad is a subtle mistake here, and would review catch it? Sensitive areas
  (auth, crypto, secrets, untrusted input, PII, deserialization, sandboxing, infra credentials),
  concurrency and irreversible steps push up. Well-specified steps backed by tests push down.
- **Ability:** can this model do the task at all? Haiku is for lookups, running commands, and small
  implementation steps whose every contract item a command checks (measured 2026-10-21: equal to
  Sonnet there; in real repos it skips the items no test checks); not design. Sonnet handles most
  implementation. Opus handles ambiguous design and hard debugging. Fable is the planner's one escalated tier
  (§ Tier table); for every other role it needs one of the four reasons in § Fable outside planning.
- **Performance / urgency:** is the user waiting? Fable turns can run for minutes, and higher effort
  is slower than lower. If the user said it's urgent, prefer a faster tier and say what that risks. Against
  `opus/medium` or `opus/high` Fable is slower and costlier, so urgency never raises a tier and is no reason for Fable.
- **Cost:** check `orch usage` first. At `WARN` stay on or below the default tier
  unless a higher one is already earned. A Fable spawn needs no user notice or approval; its `tier_choice`
  journal line, with the reason, is the record.
- **Limitations** (refusal lists last checked 2026-11-04): safety classifiers can refuse security-adjacent work (Sonnet 5.5 has the widest
  set of categories), and Haiku has no fallback when it refuses. Opus 5.5 refuses in fewer
  categories than Sonnet 5.5, so it is the safer choice for security tooling. Context is 1M on every model, so it never
  decides the choice.
- **Escalation history:** a `post-failure` escalation moves up a rung, never sideways (implementer exceptions: an exact-edit fix list, and fix rounds, which are routed fresh, or resumed when the cycle route says stay — § Fix rounds). Never jump
  from the default straight to Fable on the failure ladder (implementer ladder below); a non-planner Fable spawn needs one of the four reasons in § Fable outside planning, and "complex", "important" or "to be safe" is none of them.

## Tier table

This table lists every tier each role may run at. A tier it does not list for a role runs only on the user's
request, journaled as an `override` event. The caps in § Caps and pressure are part of it. A Fable spawn needs no
user notice or approval; the `tier_choice` or `escalation` journal line with its reason is the record. Tags as in
§ Implementer routing; the planner bench is in § Planner bench below.

A user cap (§ The factors) overrides a Never or default-only cell, so a capped role always has a tier: run it at the
nearest tier the cap allows, raising effort inside the cap. With Opus banned, planners, reviewers and the director
run at `sonnet/xhigh`; with Haiku banned, the explorer, executor and graph run at `sonnet/low`. The
implementer follows § Caps and pressure. A cap that leaves a role no tier at all is for the user (a parked
question), not for a quiet substitute.

**No role runs at `max` effort, on any model, unless the user asks for it** (journal an `override`). The hook refuses
effort `max` on every role that takes a basis, `haiku/max` and `sonnet/max` included, unless the prompt's `basis:` line is a
`user` basis whose quote is in this session; no signal, rule, failure, lesson or CLAUDE.md basis allows it.

The `orch hook tier` PreToolUse hook guards every row. The three cheap rows (Explorer, Executor, Graph) are enforced twice: the hook denies a spawn at any tier but `haiku/low` or `sonnet/low` (or under `CLAUDE_CODE_SUBAGENT_MODEL*` forcing), and each role refuses to work when its system prompt names a model other than Haiku or Sonnet. For every other role the hook denies a spawn above the Default column unless the prompt's first `basis:` line gives an allowed reason (§ Record it, Basis); a spawn at or below the default is never touched, unless its effort is `max` (above). The Mythos variant counts as above the Security reviewer's default and takes a `user` basis only. `ORCH_TIER_GUARD=0` in the env turns both checks off. A `fork` is not covered: it runs on the parent's model and neither check can tell it from any other fork.

| Role | Default | Allowed, and when | Never | Basis |
|---|---|---|---|---|
| Planner | `opus/high` | `fable/high`, only by SKILL.md § Tier selection: the user asks, a roadmap (`need: shape_roadmap` or a requested program), the planner's `need: escalate` flag (open forks and an expensive-to-undo artifact), or a plan whose design failed (`post-failure`). Never for size, "cross-cutting" or "complex". Revisions and milestone plans stay at `opus/high` | `opus/max`, `fable/max`, `opus/xhigh`, `opus/medium`, `sonnet/high`, `fable/medium`, `fable/low`, `haiku/*` unless the user asks for that tier (journal `override`); above `fable/high` nothing: a `fable/high` plan that fails on design parks a question for the user | [measured 2026-11-13, § Planner bench] |
| Implementer | `sonnet/high` | § Implementer routing and § Escalation ladder: `haiku/medium` through its gate, `haiku/high` guided, Opus by signal or ladder rung. `fable/high` only by § Fable outside planning | the cells marked never or dominated in § Cells; `fable/medium`, `fable/low`, `fable/max` | [measured 2026-10-21, 2026-10-28; judgment for Fable] |
| Code reviewer | `opus/high` | `opus/xhigh` for a large or sensitive diff. `fable/high` only by § Fable outside planning | `sonnet/*` and `haiku/*` as the reviewer; `fable/medium`, `fable/low`, `fable/max` | [judgment, observed] |
| Security reviewer | `opus/high` | `opus/xhigh` for a large or sensitive diff. `mythos/high` (`orch:security-reviewer-mythos`) only after the user accepts a Mythos offer or asks (§ Mythos security review). `fable/high` only by § Fable outside planning | `sonnet/*` and `haiku/*` (widest refusal sets, no fallback on Haiku; § The factors, Limitations); `fable/medium`, `fable/low`, `fable/max` | [judgment; model facts above] |
| Plan reviewer | `sonnet/high` | `opus/medium` if any milestone is sensitive. Runs only on a roadmap, a plan written at `fable/high` (or at a user-requested tier above `opus/high`), or a plan whose Summary names an `undo:` artifact. `fable/high` only by § Fable outside planning | `haiku/*`; `fable/medium`, `fable/low`, `fable/max` (it checks four questions, it does not re-plan) | [judgment] |
| Director | `opus/high` | `fable/high` after the user reverses an accepted verdict (rule `verdict_reversed`); `visual:` plan steps only. Otherwise `fable/high` only by § Fable outside planning | `fable/medium`, `fable/low`, `fable/max` | [judgment] |
| Explorer | `haiku/low` | the default only (read-only lookups and claim checks) | anything else, `fable/*` included | [judgment] |
| Executor | `haiku/low` | the default only (it runs commands and returns a digest) | anything else, `fable/*` included | [judgment] |
| Graph | `haiku/low` | the default only (it keeps the code index fresh) | anything else, `fable/*` included | [judgment] |
| Init | `sonnet/high` | `opus/medium` for an ecosystem with no `skills/init/references/<ecosystem>.md` | `fable/*` | [judgment] |

### Planner bench

2026-11-13 joint blinded round (harness `~/.claude/benchmarks/planner-tiers/`,
numbers in `runs/judge-2026-11-13/RESULTS.md`). Four past tasks, each planned at `opus/max` when it really ran,
were replayed from their base commit with the request verbatim and the installed `orch:planner` at five tiers;
blinded Opus judges scored each plan against an answer key built from what really happened (plan review,
revisions, review blockers, retro), with dates and tiers redacted.

| | `opus/max` | `fable/high` | `opus/high` | `fable/medium` | `opus/medium` |
|---|---|---|---|---|---|
| A atomic repo switch | 6.5 | 5.5 | 5 | 4.5 | 4 |
| B codec | 6 | 9 | 6 | 7 | 5 |
| C frame pacing | 8 | 6 | 8 | 7 | 6 |
| D agent join | 8 | 8 | 7 | 6 | 4 |
| mean score | **7.12** | **7.12** | 6.50 | 6.12 | 4.75 |
| mean cost at list prices | $8.67 | $9.14 | $2.58 | $3.99 | $1.95 |
| mean wall time | 36 min | 26 min | 9 min | 14 min | 8 min |
| wrong turns | 4 | 5 | 2 | 4 | 8 |

- **What it shows:** `opus/high` scored 0.6 under `opus/max` and `fable/high` at about a third of the cost and
  about a quarter of `opus/max`'s time, so it is the planner default. `opus/max` and `fable/high` tie; `opus/max` and `opus/high`
  differ mostly on breadth items (A's optional items and publish atomicity, D's later milestones), and on A's
  weight-3 deadlock item `opus/high` scored yes where `opus/max` scored partial. `opus/medium` is clearly worse (4.75,
  8 wrong turns). `fable/medium` sits between.
- **B, the shape finding:** `opus/max`, `opus/high` and `opus/medium` all chose a roadmap on B (6, 6, 5; the
  `opus/high` and `opus/medium` cells ran with `BENCH_ROADMAP_OK=1`, which lets the planner write the roadmap at
  its own tier). `fable/high` scored 9. That is why a chosen roadmap goes to `fable/high`, which may overrule the
  shape and write a single plan.
- **Scout replay (same day, `~/.claude/benchmarks/scout/`):** 21 historic first plans (the task's request and base
  commit), labelled by what really happened: 5 anchor (the work did need an escalated planner), 6 over-escalated,
  5 borderline, 5 held. A scout at `*/low` returned a planner tier from the request and the repo. Arms: E = the
  new strict rubric plus read-only exploration, N = the new rubric without tools, O = the old SKILL.md rubric
  plus exploration, M = open forks and an expensive-to-undo artifact only, M2 = M plus silent invariants.
  Escalated overall (of 21): E-`fable/low` 3, E-`sonnet/low` 1, E-`opus/low` 1, N-`fable/low` 0, O-`fable/low` 18,
  M-`sonnet/low` 1, M2-`sonnet/low` 1. Anchors escalated (of 5): 1, 0, 0, 0, 5, 1, 1 in the same order. The
  orchestrator's real history under the old rule escalated 15 of 21 with the anchors 5 of 5. No arm separated the
  anchors from the over-escalated cases: the old rule escalated 18 of 21, the new rule 0 to 3 of 21 while missing
  most anchors, and exploration did no better than none. So the escalation decision is not made by the
  orchestrator or a scout up front; the `opus/high` planner raises `need: escalate` from evidence it found.
- **Caveats:** 1 rep per cell; keys built from the `opus/max` run's history; all four tasks were `opus/max`-worthy
  when they ran, so the bench cannot show that `opus/high` suffices on easier work; a score gap under one point is
  not a ranking.
- **Not tested:** `fable/max`, `opus/xhigh`, `sonnet/high`, and any non-planner role. Vendor claim, not ours: `fable/high` ≈
  `opus/max` on FrontierCode 2.0 (45.3% vs 45.5%) at about half the cost per task (claude.dev post, 2026-11-09).

### Fable outside planning

For every role except the planner, `fable/high` needs one of these four, and the orchestrator decides and
journals which:

1. The role's highest listed Opus tier failed on the same work: the implementer's `opus/high` rung, a code or security reviewer's `opus/high` (or `opus/xhigh`, where its row lists it), the plan reviewer's `opus/medium`. The director has no token for this reason; after a reversed verdict it uses reason 4.
2. A named capability Opus lacks, stated as a claim the orchestrator checks before spawning.
3. A measured result in this file where Fable beats the Opus tier for that role. None exists yet: the bench
   above is planner-only.
4. A route this file prescribes: the implementer's fix-and-check cycle 3 (§ Fix rounds), or the director after
   the user reverses an accepted verdict (§ Tier table). Urgency is not a reason: it never raises a tier.

"Complex", "important" and "to be safe" are not reasons. A role that wants Fable returns `blocked` with
`need: tier — <reason>`; the orchestrator grants it, picks an Opus rung instead, or re-briefs, and journals the
decision.

### Mythos security review

A security review on `mythos/high` is optional and never automatic: the user accepts an offer or asks (`REVIEW.md` § Mythos security review has the four
offer points, the offer form, the run path and the journal line). `mythos/high` is the only Mythos tier. It is not on the failure
ladder, never a rung toward Fable and never a Fable substitute; no other role runs it.

- **Severe class** (the `severe` offer; your judgment over the plan's `boundary` steps, journaled with the class in `areas`): authn/authz decisions;
  crypto, key or token handling; parsing or deserializing untrusted input on a network-exposed path; sandbox or permission checks;
  memory-unsafe code handling untrusted input; code execution from input (eval, shell-out). A `boundary` step outside these gets
  the normal `opus/high` review with no offer.
- **Switch:** the automatic offers (`severe`, `program_end`, `init_first`) fire only when `orch setting get mythos_review` prints `on`:
  the orch-pane checkbox "Offer Mythos security reviews" (More tab, Advanced options) writes it, and it is off by default. Off means no
  offer, no question and no journal line; the normal `opus/high` review rule is untouched. The user's own request ("Mythos review")
  runs whatever the setting says.
- **Offer form:** a panel question (`orch ask`, reversible, `--blocks` only the security review), never assumed. The `severe` offer
  recommends Mythos. Finish-point offers (`program_end`, `init_first`: whole repository, `orch brief security --whole-repo`) recommend Mythos
  when usage is `OK` and `opus/high` at 5h `WARN`, `STALE` or `UNKNOWN`: no proactive Mythos under pressure, as with Fable.
- **Failure:** a run that fails (no access, 404 under an API key, refusal) falls back to `opus/high` on the normal subagent path,
  journaled; the offer is not repeated in that task. A declined offer changes nothing about the security rule.
- **Timing:** finish-point offers run before the merge (`REVIEW.md` step 10), so the findings are fixed on the task branch.

## Implementer routing

Tags: [measured] = the 2026-10-21 implementer benchmark (12 tasks × 3 reps per setting, 216 runs,
hidden tests plus blinded Opus review); [observed] = orchestration journals and transcripts;
[judgment] = reasoned, not measured.

### Default: `sonnet/high`

Equal to `haiku/medium` on small, fully checkable steps; better on real-repo replays (review score
8.56 vs 7.89; 0 vs 4 medium issues, all of them contract items no test checked — Sonnet's one issue
was help text contradicting the code); the fastest cell at that quality [measured]. Real spawns
make 7–10× the benchmark's requests at 3–5× its peak context [observed], where Haiku's price edge
shrinks (the 100K price step) and a skipped item costs a review round (~$2 per `opus/high` review
run, plus a fix pass). So Haiku gets only the steps its gate admits.

### Signals — read at spawn time

| Signal | Holds when | Source |
|---|---|---|
| `lite` | the brief says `mode: lite` | `status.md` |
| `history` | this work (the step, or the code a fix touches) already ran and failed: a routed review finding, `blocked: stuck`, a looping check-in, a `[ ]` in its `contract-check` | `review.md`, `status.md`, `notes.md` |
| `flag` | the planner flags the step as a concurrency protocol, a complex or performance-sensitive algorithm, or a delicate state change (persisted format, migration, irreversible op), or names `opus/*` for it **with one of those reasons**; a roadmap row's tier is the planner's budgeting estimate and never a flag (each step is routed from the milestone's `plan.md`), and "sensitive" or "security" alone is not a flag reason | plan Summary, the step, Risks |
| `boundary` | the step implements security-bound logic: an authn/authz decision, crypto/key/token handling, parsing or deserializing untrusted input, a sandbox or permission check, credential-bearing deploy config | step 5 list + the step's `do:` |
| `sensitive` | the step's files are in a sensitive area, boundary or not | plan `sensitive areas:`, Files touched |
| `unknown_cause` | the step has to find a cause (investigate, profile, bisect, "why does X"), not apply a stated fix | the step's `do:` |
| `refusal` | the work is in a classifier domain: exploit, malware or offensive tooling; training or distilling AI models; dual-use bio | the step |
| `guide` | the step's `guide:` names a file and `orch plan-check` reported no guide failure (it exists, has its four sections, and every path it cites exists) | the step, plan-check output |
| `size`, `mechanical` | the step's `S/M/L`; mechanical = rename, move, wire or boilerplate after a pattern the plan names, no new behaviour | the step |
| `files` | paths in the step's `files:` | the step |
| `unchecked` | contract items and `done when` lines that map to no command in the step's targeted verification (tests, goldens, validators, typecheck, a grep) and to no test case the contract lists with inputs and expected output | contract + Verification |
| `prose` | the step must write text that states behaviour: docs, README/FORMAT, help or usage text, explanatory comments, changelog, user-facing copy (renaming inside prose is not prose) | the step |
| `words` | words in the step's `do` + `contract` + `done when` + its verification lines | the step |
| `extras` | the step has `sketch:` or `visual:`, or adds flaky-prone tests (async, timer, concurrency, browser) | the step |
| `urgent` | the user is waiting on this step or said it is urgent | conversation |
| `caps` | user caps (no Haiku / no Opus / Sonnet only / no Fable / an effort ceiling), and repo-lesson caps such as "no cheaper tiers" | conversation, the lessons (`LESSONS.md` index) |
| `usage` | `orch usage` state and the 7d % | pre-flight |

Not used: repo size (Haiku was clean on the 1,260-file R3 repo and skipped items on 187–284-file
ones), or brief length on its own (clean up to 1,104 words when every item was checked; skips on
1,017–1,236-word replays) [measured].

### Procedure — first match wins

1. `lite` → `opus/medium` (it must plan as well as code); `opus/high` at the edge of lite eligibility (the eligibility check passed but you recorded a caveat: an open design choice, a borderline file count, or a near-sensitive area). Never Haiku (unmeasured at planning) or Fable (that need means standard mode). [observed: 12 lite tasks, 0.5 review rounds on average]
2. `history` → § Escalation ladder.
3. *(retired 2026-11-06: a planner can no longer route a step to Fable. Fable comes only from the § Escalation ladder or § Fable outside planning.)*
4. `flag`, `unknown_cause` or `refusal` → `opus/medium` (`proactive`). `boundary` alone → `sonnet/high`: the security review is due on it (SKILL.md step 5), and that review, not the writer's tier, is the security check. `boundary` when the user declined a due security review → `opus/high`. [judgment since 2026-10-28; was `opus/medium`]
5. `guide`, with G1 and G6 holding → `haiku/high`. The guide replaces G2–G5: size, unchecked items, prose and brief length don't bar a guided step. [measured 2026-10-28, see § Guided Haiku]
6. The Haiku gate passes → `haiku/medium`. [measured]
7. Otherwise → `sonnet/high`. [measured]
8. Apply § Caps and pressure, then journal the `tier_choice` with the deciding signals in `tradeoff`.

At the plan gate, show the tier this gives each step, one line per step (step → tier → deciding
signal). Spawn-time facts (history, caps, usage) can still change it.

### Haiku gate — every line must hold

- G1. Procedure steps 1, 3 and 4 didn't fire (on a fix round, judge the step's own signals; `history` alone doesn't fail G1); not `boundary`; not `sensitive`; no `extras`.
- G2. One plan step per spawn; `size` S, or M when `mechanical`; `files` ≤ 5, or ≤ 15 when `mechanical`.
- G3. `unchecked` = 0.
- G4. No `prose`.
- G5. `words` ≤ ~1,100.
- G6. Not `urgent`; no cap excludes Haiku.

[measured, fitted after the results] On the 8 benchmark tasks this gate admits (M1–M3, O1–O3, T2,
T3), `haiku/medium` scored 9.58 (24/24 hidden-test passes, 1 medium issue) against `sonnet/high`'s
9.54 (24/24, none), at 0.10× the cost and 1.3× the wall time. The 4 it rejects (T1 for its
concurrency tests, R1–R3 for unchecked items and prose) include both replays where Haiku skipped
items; across the 4, 8.25 vs 8.67.
G2's and G5's bounds are the largest admitted tasks (15 files, 1,104 words), not known failure points.

### Guided Haiku

A planner-written guide (`templates/guide.md`: where each part goes and the existing pattern to model it
on, a checklist of every brief item, the verify commands, repo pitfalls) is what Haiku lacked on long and
real-repo steps. Benchmark 2026-10-28 (`~/.claude/benchmarks/implementer-tiers/baselines/2026-10-28-guided-full`,
12 tasks × 2 reps, all on the same role, one blinded Opus review round): `haiku/high` + guide 9.46 (1 medium,
0 high, 24/24 hidden tests), unguided `haiku/high` 9.12 (5 medium, 1 high, 23/24), `sonnet/high` 9.29
(1 medium) and `sonnet/high` + guide 9.25 — the guide doesn't help Sonnet. Guided Haiku was weakest on the
real-replay band (8.50 vs Sonnet's 8.67–8.83; its one issue a skipped brief item), ran 0.22× Sonnet's bench
cost and 1.75× its wall time. Real spawns are 7–10× the bench's requests, so the real price edge is smaller.
No pattern (a new project's first steps, code with no precedent) → no guide → Sonnet; this split is
judgment, not measured (every benchmark task was an existing repo). [measured; judgment for the split]

When a Haiku spawn returns `done`, read its `contract-check` in `notes.md` before anything else: a
`[ ]`, or fewer lines than the step has contract items, re-routes the step to `sonnet/high`
(`post-failure`) before review. A `haiku/*` return of `blocked` with `need: retier` re-routes it to
`sonnet/high` as `proactive`, not `post-failure`: it is not a failure, so there is no prior pass to name; journal it as a `blocker` with `need: retier`.

### Fix rounds, pilots, visual and parallel steps

- **Fix rounds** (one batch per review, SKILL.md § Review loops) start at `sonnet/high` whatever tier wrote the code — no writer floor. They go to
  `opus/medium` only when the fix itself carries a `flag` (it changes the concurrency protocol, the
  algorithm or the state change the step was flagged for, not a rename or a log line beside it),
  `unknown_cause` (the finding's cause must be found), or `refusal`, or to `opus/high` by the ladder: a class already
  raised in an earlier round of this task — `orch brief fix` prints a `class repeat:` line for it (`post-failure`, `review_pattern`). A step that already climbed
  the ladder after a failure in this task (a `post-failure` escalation, not a proactive signal) keeps the rung it
  reached for its later fix rounds and climbs from there (Sonnet already had trouble with it). Security-reviewer findings
  follow the same rule; the security reviewer re-reviews the fix. One exception downward: an **exact-edit list** — at most 5 routed findings, each with `file:line` and
  a literal suggested change, none naming a class or invariant, none from the security reviewer,
  on code Haiku didn't write, with G1 and G6 holding — may go to `haiku/medium`. [judgment]
- **Fix-and-check cycles** (up to 3 per code-review round, SKILL.md § Review loops) move the implementer only when the
  implementer failed; the reviewer keeps its tier so it can be resumed. Cycle 1 is routed as above. For cycle 2 and 3,
  `orch brief fix` prints the **cycle route** from the check's findings:
  - **climb** when any open item is a routed finding the check reports not fixed, or a new finding with
    `cause: from-fix` (a missing or unreadable `cause:` reads as from-fix; an `S<n>` id always climbs). Cycle 2 goes one
    rung up the ladder from cycle 1's tier (`sonnet/high` or `opus/medium` → `opus/high`); cycle 3 goes to `fable/high`, or stays
    there if the ladder already reached it. Cycle 3 skips a rung only when cycle 1 ran below `sonnet/high` (an exact-edit list at
    `haiku/medium`). Under a cap cycle 3 goes to the cap's highest rung (No Fable: `opus/high`; No Opus: `sonnet/xhigh`) when
    cycle 2 ran below it. When cycle 2 already ran at that rung, cycle 3 is not started automatically: park a question
    (`orch ask`) first, whose options are to lift the cap for this one pass (`fable/high`, or the next rung the user allows) or
    to spend cycle 3 at the capped tier; the answer decides cycle 3's tier, and the 3-cycle cap does not change.
    A climb is a `post-failure` fresh spawn (the tier changed, so `--reused` refuses), given the prior diff, notes and the
    check's findings, with basis `failure | fix_cycle` (cycle 2 or 3). If the user picks the capped tier the tier is the same and
    `--reused` would not refuse: still spawn fresh, never `--reused`.
  - **stay** when every open item is a new finding with `cause: other` (a pre-existing defect, or scope the orchestrator
    added): the same tier, and the same implementer resumed with `orch spawn implementer --reused` (SKILL.md step 7), not
    a `post-failure` spawn and no `fix_cycle` token.
  - An open item no implementer can act on (a live check, a user decision) is parked with `orch ask`, not re-routed.
  Cycle 3 is the last automatic pass before the user (`failure | fix_cycle`). The cycle cap is never raised
  (SKILL.md § Review loops): a blocker open after cycle 3 is a parked question, and any further Fable pass follows only if the user
  picks it there. [judgment]
- Code Haiku wrote that gets any routed finding → `sonnet/high` (`post-failure`).
- A round-2 finding in a class already raised in round 1 → the next rung (`post-failure`,
  `review_pattern`); "already raised" is the `class repeat:` line `orch brief fix` prints for a finding's `class:`
  (matched exactly; a recommendation, `orch spawn` does not refuse). At the cap, `REVIEW.md` step 9 and SKILL.md § Review loops.
- **Pilots:** a mechanical step that passes the Haiku gate and whose items each have their own check pilots at `haiku/medium`. It
  continues at `haiku/medium`, in spawns of ≤ ~10 items, only if the pilot passed its gates with
  every `contract-check` line `[x]`; otherwise offer the retier to `sonnet/high` at the pilot gate. Other pilots run
  at the routed tier. [judgment]
- **Visual steps:** route by the mechanical difficulty, never Haiku. Don't raise for taste; the
  director owns it. [current rule]
- **Parallel tracks:** route each track on its own.

### Escalation ladder

`haiku/medium | haiku/high (guided) → sonnet/high → opus/high → fable/high`, then a planner revision or the user (`opus/medium` is the first route for Opus signals, not a rung from `sonnet/high`) — at most one rung per failure,
never sideways or down for the same work (one exception: an exact-edit fix list, above).

| Failing tier | Failure | Next | Why |
|---|---|---|---|
| `haiku/medium`, `haiku/high` (guided) | any routed finding; a check still failing after its three strikes; a `[ ]` in `contract-check` | `sonnet/high` | Don't raise Haiku's effort: at `high` it skipped the same items on replays (4 medium issues, as at medium); `max` fixed that at 1.9× `sonnet/high`'s cost and 3.8× its wall time [measured] |
| `sonnet/medium` (caps, pressure, saver) | any routed finding | `sonnet/high` | escalate on the first review failure [current rule] |
| `sonnet/high` | round-1 findings | fix at `sonnet/high` | [current rule] |
| `sonnet/high` | the same class again in round 2 (a `class repeat:` line); `stuck` where the check is right and the approach keeps failing (an unfixed flaky test is `stuck`) | `opus/high` | change model, not effort: Opus costs 2× Sonnet per token [list prices]; `sonnet/xhigh` is for the no-Opus cap [judgment] |
| `opus/medium` | round-1 findings that are neither diligence nor ability failures (routine review findings) | fix at `opus/medium` | same as Sonnet's round 1 [current rule] |
| `opus/medium` | diligence: an omission, an edge case the contract named, thin tests, an unverified claim — the design is right | `opus/high` | raise effort within the model [judgment] |
| `opus/medium` | ability: the same class after the Opus pass (a `class repeat:` line), the wrong mechanism twice, `stuck` on a hard item | `opus/high` | Fable on the failure ladder only follows a failed `opus/high` pass [current rule 2026-12-21; was `opus/max`] |
| `opus/high` | any | `fable/high` | no user notice; journal the `escalation` event with the reason (reason 1 of § Fable outside planning); no `opus/max` rung: `max` runs only on the user's request [current rule 2026-12-21] |
| `fable/high` | any | planner revision if the plan is the problem, else the user | no `fable/xhigh` unless the user asks [judgment] |

- **A plan defect at any rung** (the contract can't hold as written) goes to a planner revision, not
  a tier raise; an environment need (sudo, a device, a denial) goes to SKILL.md's rung ladder. [current rule]
- **Skip a rung** only when the failure reveals a signal the first routing missed: run the
  procedure again with it (a Haiku step that turned out to touch concurrency → `opus/medium`). [judgment]
- **Fable** (implementer and every other non-planner role) needs one of the four reasons in § Fable outside planning. The failure ladder alone reaches it only after a failed `opus/high` pass on this work (fix-and-check cycle 3 is the other route), never from Haiku, Sonnet or `opus/medium`, and no planner flag starts it. [current rule]
- **Under a cap** the ladder ends at the cap's highest rung (No Fable: `opus/high`; No Opus: `sonnet/xhigh`), then the user. Fix-and-check
  cycle 3 follows the same rule: when cycle 2 already ran at that rung, it starts only after the user's answer to a parked
  question (§ Fix rounds). [judgment]
- Every `post-failure` pass gets the prior diff, notes and findings (SKILL.md).

### Cells

| Cell | Verdict | Use when | Never when | Basis |
|---|---|---|---|---|
| `haiku/low` | dominated by `haiku/medium` | — | always | [measured] the only hidden-test failure in 216 runs, a README cut short mid-rename, a self-added deadlocking test |
| `haiku/medium` | gated | the Haiku gate holds; exact-edit fix lists; mechanical pilots | the gate fails; as an escalation target | [measured] |
| `haiku/high` | guided | steps with a `guide` (procedure step 5) | unguided steps: 9.42 vs medium's 9.58 on admitted tasks at 1.2× the cost; on replays the same skips at 3× | [measured: 2026-10-21 unguided, 2026-10-28 guided] |
| `haiku/xhigh` | dominated (expected) by `sonnet/high` | — | always | [judgment] lies between measured high and max |
| `haiku/max` | dominated by `sonnet/high` | — | always: no skips, but 1.2–1.9× `sonnet/high`'s cost and 3.8–5.8× its wall time | [measured] |
| `sonnet/low` | excluded | — | always: early stops and skipped verification on long agentic tasks | [judgment, reference] |
| `sonnet/medium` | caps and pressure only | a cap excludes Haiku and the step passes the gate, at 5h WARN; a user effort ceiling; 7d saver routing | otherwise: 9.00 vs 9.54 on admitted tasks, about equal on replays, for 0.74–0.83× the cost | [measured] |
| `sonnet/high` | **default** | everything the procedure doesn't route elsewhere, `boundary` steps (with their security review) and fix rounds included | `flag`, `unknown_cause`, `refusal`; `boundary` with the security review declined; lite | [measured, observed; judgment for `boundary`] |
| `sonnet/xhigh` | cap only | no-Opus cap: Opus-signal steps, first escalation | Opus is allowed (`opus/medium` is the better buy) | [judgment] |
| `sonnet/max` | user request only | the user asks for it | the no-Opus cap (it ends at `sonnet/xhigh`); any route this file prescribes | [judgment, 2026-12-21] |
| `opus/low` | excluded until benchmarked | — | — | [judgment] first candidate for the next benchmark |
| `opus/medium` | signal tier | Opus signals (`flag`, `unknown_cause`, `refusal`); lite; a fix round that carries one of those signals | gate-passing or plain steps; `boundary` alone; routine fix rounds; as a rung after a failure at `sonnet/high` | [observed, reference] |
| `opus/high` | rung 3 | post-failure from `sonnet/high` (the same class again, `stuck`) or from `opus/medium` (diligence, ability); `boundary` when the user declined a due security review; lite at the edge | as a first route for gate-passing or plain steps | [judgment, observed] |
| `opus/xhigh` | unused on the ladder | a user request; a reviewer tier for a large diff | as an implementer rung: the ladder goes `opus/high → fable/high` | [judgment] |
| `opus/max` | user request only | the user asks for it | any route this file prescribes (the ladder, a cap, a cycle); the hook refuses it without a `user` basis | [judgment, 2026-12-21] |
| `fable/low`, `fable/medium` | never (benchmark candidates) | — | — | [measured as planner, 2026-11-13] `fable/medium` scored 6.12 against 7.12 for `opus/max` and `fable/high` and 6.50 for `opus/high`; no measured gain over Opus for implementers [judgment] |
| `fable/high` | last rung | after a failed `opus/high` pass on this work; fix-and-check cycle 3; the other reasons of § Fable outside planning; the user's request | straight from Haiku, Sonnet or `opus/medium` without a listed reason; a planner flag; "complex", "important", "to be safe" | [current rule]; [measured] only for planners |
| `fable/xhigh` | on the user's request | the user asks after `fable/high` failed and the plan holds | otherwise | [judgment] |
| `fable/max` | never for implementers | — | — | [judgment]; as planner, user request only (§ Tier table) |

### Caps and pressure

| Situation | Routing | Basis |
|---|---|---|
| No Haiku, or a repo lesson such as "no cheaper tiers" | gate-passing steps, pilots and exact-edit fixes → `sonnet/high` (`sonnet/medium` is allowed at 5h WARN, not required) | [observed] |
| No Opus (and so no Fable unless the user says otherwise) | Opus-signal steps → `sonnet/xhigh`; ladder `haiku/medium → sonnet/high → sonnet/xhigh` → the user. Fix-and-check cycle 3 after cycle 2 ran at `sonnet/xhigh`: a parked question first (§ Fix rounds) | [judgment] |
| Sonnet only | as no Opus; gate-passing steps → `sonnet/high` (`sonnet/medium` at 5h WARN) | [measured] |
| No Fable | the ladder ends at `opus/high` → the user. Fix-and-check cycle 3 after cycle 2 ran at `opus/high`: a parked question first (§ Fix rounds) | [judgment] |
| Effort ceiling, e.g. ≤ medium | `haiku/medium` gated, `sonnet/medium` otherwise, `opus/medium` for signals; escalate by model only | [observed] |
| 5h WARN, STALE or UNKNOWN | no proactive `opus/high`, except a `boundary` step whose due security review the user declined (it keeps `opus/high`; if that can't run, pause); signal steps keep `opus/medium` (the plan earned it); no proactive Fable (an earned post-failure Fable pass still runs); finish-point Mythos offers recommend `opus/high` (§ Mythos security review); batch fix findings; never send a step that fails the gate to Haiku for budget — pause instead | [judgment] |
| 5h STOP | pause (SKILL.md) | [current rule] |
| 7d ≥ 90% | ask as a parked question (SKILL.md § Checkpoints and questions: recommended option first; recommend continue-as-routed when the remaining work is flagged or sensitive, otherwise saver routing): continue as routed; **saver routing** — unflagged, non-`sensitive` steps that fail the gate → `sonnet/medium`, the gate admits any M step, `algorithm`/`state` flags → `sonnet/high` with the sketch and escalation on the first failure, Opus kept for concurrency, `unknown_cause`, `refusal`, `boundary` stays `sonnet/high`; or hold until the reset | [measured for `sonnet/medium`; judgment for the rest] |
| User waiting / urgent | no Haiku; gate-passing steps → `sonnet/high`; Opus signal steps keep Opus, and say it is slower; no `opus/high` unless earned; urgency raises no tier, and is no reason for Fable | [measured wall time; judgment] |

When a cap blocks a needed escalation, tell the user what it is costing; don't quietly break it.
Never lower a `boundary` or `sensitive` step's tier for budget or usage pressure; pause instead. When a cap removes a tier a rule requires (lite mode with no Opus, the end of an effort-ceiling ladder), ask the user (a parked question) instead of picking a substitute.

### Cost and latency

The benchmark column and every cell marked old were recorded by 2026-10-22, before the Sonnet cache-read correction of 2026-11-04, so Sonnet's are overstated. Cells not marked old are implementer runs since 2026-11-20, recomputed 2026-12-01.

| Tier | Benchmark $/run · wall (admitted tasks; replays) | Real spawns, recorded medians | Same tokens vs Sonnet |
|---|---|---|---|
| `haiku/medium` | $0.022 · 94 s; $0.079 · 222 s | none yet | 0.07–0.36× by context (+ its extra turns) |
| `sonnet/medium` | $0.161 · 47 s; $0.444 · 191 s | 9 runs: 34 requests, $0.91, 5.6 min (old; one run since 2026-11-20 is too few) | 1× (fewer tokens) |
| `sonnet/high` | $0.219 · 71 s; $0.536 · 235 s | 361 runs: 55 requests, 192K peak, $1.95; 13.6 min (p75 41) (minutes old) | 1× |
| `opus/medium` | — | 118 runs: 52 requests, 165K peak, $3.32; 27 min (p75 50) (minutes old) | 2× |
| `opus/high` | — | 24 runs: 76 requests, 179K peak, $4.33 | 2×; ~1.3× `opus/medium` per spawn (since 2026-11-20) |
| `fable/high` | — | 2 runs (old; none since 2026-11-20) | ~3.1× at Fable 5.2 prices (3.9× at 5.1's); turns can run many minutes |

"Recorded" is transcript usage at list prices (`role-cost.py`'s method). 47% of implementer requests
are logged with a placeholder output count, so the dollars are lower bounds, and Opus's per-spawn
figures carry its harder steps. Minutes come from journal `return.duration_ms`, which has been null since 2026-11-20, so the minutes are old. Not-old cells: `python3 plugin/bin/role-cost.py --since 2026-11-20` (runs, median requests, median peak; the implementer rows); median $ is the median of the same script's per-run costs.

### Tell the user

(Not a Fable spawn: it needs no notice; its journal line is the record.)

- At the plan gate: the per-step tier map.
- Once, when a cap blocks an escalation or holds an Opus-signal step below Opus, with what it risks.
- At 7d ≥ 90%: the saver question above. At 5h WARN: SKILL.md's one line.
- When an Opus-signal step keeps Opus while the user is waiting: that it is slower, and why.

## Record it

Every `tier_choice` and `escalation` journal event, and the spawn brief, carries a **`tradeoff`**
line: what this tier buys and what it gives up, naming the factors that decided it. For example:
`"haiku/medium: gate holds (S, 3 files, 7/7 contract items test-checked, no prose); gives up depth on anything unlisted — any finding moves it to sonnet/high"`.
A default-tier choice can use `"default: no factor pushes up or down"`.

### Basis

A spawn above the Default column of § Tier table, or at effort `max` on any role (a `user` basis only), carries one line, first in its prompt (`orch brief --basis`
prints it; `orch spawn --basis` checks it and journals it):

```
basis: user | "<the user's own words, 12+ characters>" [| Q<n> <repo>/<slug>]
basis: signal | <token> [| <step or finding id>]
basis: rule | <token>
basis: failure | <token>
basis: lesson | <global|repo>/<YYYY-MM-DD-slug>
basis: claude-md | <path to CLAUDE.md or CLAUDE.local.md> | "<quote>"
```

`user` takes any role and any tier; the hook checks it against this session's transcript (typed, queued, a `-p`
prompt, an AskUserQuestion answer, or a pane answer cited by `Q<n> <repo>/<slug>` that the user gave after this
session started). A resumed or compacted session keeps its transcript, so there is no form that names another session.
`lesson` and `claude-md` are checked against the text they cite and stop at `fable/high` (the highest tier any token
below reaches; above it only `user` counts): a lesson file must be `status: open` and its `role:` line must name the
spawned role; a `CLAUDE.md` must be one this session loaded (an `instructions` attachment in the transcript lists it)
and must hold the quote. The other three are checked for form and against this table only: a token must be in it, for the
spawned role, at or below the highest tier. Under a cap the same token applies and the tier is lower (`signal | flag` at
`sonnet/xhigh` with no Opus; `failure | class_repeat`, `stuck` or `prior_tier_failed` at `sonnet/xhigh`). Effort `max` takes a `user` basis only, on every model. `--trigger` is the `escalation` event's value for the same route; reviewer, director and init routes have
no escalation event (`—`: `tier_choice` only). A route this file allows with no row here is refused until a row is added;
`tests/python/test_tiers.py` reads this table and compares it with the guard.

| Token | Kind | Roles | Highest tier | Stands for | `--trigger` |
|---|---|---|---|---|---|
| `flag` | signal | `implementer` | `opus/medium` | Procedure item 4, cell `opus/medium` | `plan_flag` |
| `unknown_cause` | signal | `implementer` | `opus/medium` | Procedure item 4, cell `opus/medium` | `plan_flag` |
| `refusal` | signal | `implementer` | `opus/medium` | Procedure item 4, cell `opus/medium` | `plan_flag` |
| `lite` | signal | `implementer` | `opus/medium` | Procedure item 1 (lite plans and codes), cell `opus/medium` | `plan_flag` |
| `boundary_declined` | signal | `implementer` | `opus/high` | Procedure item 4 (`boundary` with the security review declined), cell `opus/high` | `plan_flag` |
| `lite_edge` | signal | `implementer` | `opus/high` | Procedure item 1 (edge of lite eligibility), cell `opus/high` | `plan_flag` |
| `class_repeat` | failure | `implementer` | `opus/high` | Ladder row `sonnet/high`, the same class again; § Fix rounds | `review_pattern` |
| `stuck` | failure | `implementer` | `opus/high` | Ladder row `sonnet/high`, `stuck` | `blocker` |
| `diligence` | failure | `implementer` | `opus/high` | Ladder row `opus/medium`, diligence | `review_pattern` |
| `ability` | failure | `implementer` | `opus/high` | Ladder row `opus/medium`, ability | `review_pattern` |
| `fix_cycle` | failure | `implementer` | `fable/high` | § Fix rounds, a fix-and-check climb (cycle 2 or 3); for cycle 3, reason 4 of § Fable outside planning | `review_pattern` |
| `prior_tier_failed` | failure | `implementer` | `fable/high` | Ladder row `opus/high`, any failure; reason 1 of § Fable outside planning | `prior_tier_failed` |
| `prior_tier_failed` | failure | `planner` | `fable/high` | Tier table, Planner: a plan whose own design failed (`post-failure`) | `prior_tier_failed` |
| `kept_rung` | failure | `implementer` | `fable/high` | § Fix rounds: a step that reached `fable/high` keeps it; cell `fable/high` | `prior_tier_failed` |
| `opus_failed` | failure | `code-reviewer`, `security-reviewer`, `plan-reviewer` | `fable/high` | § Fable outside planning, reason 1: the role's highest listed Opus tier failed on this work | `prior_tier_failed` |
| `need_escalate` | failure | `planner` | `fable/high` | Tier table, Planner: `need: escalate` with forks and an undo artifact | `planner_escalate` |
| `premise_broke` | failure | `planner` | `fable/high` | Tier table, Planner: a roadmap revision after a broken premise | `blocker` |
| `shape_roadmap` | rule | `planner` | `fable/high` | Tier table, Planner: a roadmap (`need: shape_roadmap`) | `plan_shape` |
| `large_diff` | rule | `code-reviewer`, `security-reviewer` | `opus/xhigh` | Tier table, reviewers: a large diff; cell `opus/xhigh` | — |
| `sensitive_diff` | rule | `code-reviewer`, `security-reviewer` | `opus/xhigh` | Tier table, reviewers: a sensitive diff; cell `opus/xhigh` | — |
| `sensitive_milestone` | rule | `plan-reviewer` | `opus/medium` | Tier table, Plan reviewer: a sensitive milestone | — |
| `no_reference` | rule | `init` | `opus/medium` | Tier table, Init: an ecosystem with no reference file | — |
| `verdict_reversed` | rule | `director` | `fable/high` | Tier table, Director: the user reversed an accepted verdict; reason 4 of § Fable outside planning | — |
| `capability` | rule | `implementer`, `code-reviewer`, `security-reviewer`, `plan-reviewer`, `director` | `fable/high` | § Fable outside planning, reason 2 | `capability` |
| `measured` | rule | `implementer`, `code-reviewer`, `security-reviewer`, `plan-reviewer`, `director` | `fable/high` | § Fable outside planning, reason 3 | `measured` |

The Mythos variant (`mythos/high`) has no token: only a `user` basis (the user accepts the offer or asks). Do not
pick a token for a route it does not describe; a wrong label is recorded, not caught, and misleads the audit trail.
