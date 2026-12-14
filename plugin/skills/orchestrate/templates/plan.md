# Plan: <task-slug>

- tier: <model>/<effort> (opus/high; fable/high when escalated — SKILL.md § Tier selection)
- tradeoff: <the orchestrator's one-line tier tradeoff, verbatim; for an escalated tier say which trigger (user, roadmap, planner flag, design failure); after a failed plan say which tier failed>
- repo: /abs/path
- base branch: <branch>
- planned at: <UTC>
- planned against: <sha of the base branch tip the plan was written against>
- status: draft | approved | revised (rev N)

<!-- Guidance comments like this one are for you; delete them as you fill each section.
     Every section below is required. If one genuinely doesn't apply, write "None." and why. -->

## Summary

<!-- At most ~40 lines plus one line per step. This is what the user reads at the approval gate and
     what every later role reads first, so it must stand on its own. Detail belongs in the sections
     below. -->

- shape: single — <neither roadmap test holds, or why: the user did not ask for a roadmap, and no later work waits on an earlier result>
- undo: <artifact expensive to reverse: persisted format, schema/migration, public API, security/network boundary, live prod/infra, install path every session uses> | none
- goal: <one sentence>
- approach: <2–4 bullets>
- steps: <one line each — `N. <title> — <what it achieves> (S|M|L)`>
- decisions needing the user: <D-ids from ## Decisions, or "none">
- needs from user: <sudo, exclusive VM/device, credentials, commands auto mode may deny — or "none">
- files: <count>; sensitive areas: <list from SKILL.md step 5, or "none">
- checkout: full | sparse: <dirs>   <!-- sparse when the repo has ≥ 100,000 tracked files: every dir the steps edit, build or test in -->
- scope: whole repo | <dirs> — <why>   <!-- where searches start; impact questions (callers, includers, overrides) always search the whole tree -->- implementer tier: <model>/<effort> (default sonnet/high) — <why>
- parallelization: sequential | <N> disjoint tracks
- sketched steps: <step numbers, or "none">
- guided steps: <step numbers with a guide (routed haiku/high), or "none">
- visual steps: <step numbers run with a director, or "none">
- top risks: <at most 3>

## Goal

<!-- What the user asked for, one short paragraph, in their terms. -->

## Findings

<!-- What you verified by reading code, docs, or running things. Cite absolute paths with :line
     where a location matters. Cite, don't paste: quote only the lines a step depends on. -->

### Verified

### Assumptions (not verified)

<!-- Each with why it couldn't be checked. Never assert behaviour you did not read. -->

## Decisions

<!-- One entry per design choice with more than one defensible answer. -->

- **D1 <title>** — <choice>. Rejected: <alternative> (<why>). Status: decided | needs user (reversible: yes|no)

## Approach

<!-- The design as a whole and why it holds together. Close calls: say so. -->

## Steps

### Step 1 — <title>

- size: S | M | L  <!-- L = expect well over ~40 tool calls -->
- depends: <step ids this step needs finished first, e.g. 1, 2 — or none>
- files: <absolute paths>
- context: <optional; file — purpose; symbols@line, so the brief can say what to read first>
- do: <what changes>
- contract: <BINDING — the interfaces/signatures, invariants, edge cases, and specific test cases
  this step must satisfy. Breaking one means the implementer stops and reports.>
- sketch: sketches/step-1.md | none
- guide: guides/step-1.md | none  <!-- the Haiku route: TIERS.md § Implementer routing, template guide.md -->
- pilot: <first ~5 items run alone to measure cost before the rest> | none  <!-- steps with ~20+ similar items -->
- visual: <what the director judges by eye, and the reference> | none  <!-- only where acceptance needs eyes, not a number -->
- done when: <how the implementer knows it worked: this step's own targeted checks, never the whole gate>

<!-- The orchestrator runs the final gate beside review; `orch plan-check` warns on a `done when` that asks
     for it. Rare exception: add a `full-gate: <why this step must run the whole gate>` field to the step
     (same list form as the fields above). -->

<!-- Write a sketch (template: sketch.md) only for a step where a first attempt at the implementer's
     tier is likely to go wrong: an algorithm core, a concurrency protocol, a delicate state change.
     Most steps get none. A sketch is non-binding; the contract is what gets enforced. -->

## Files and areas touched

<!-- Flat list of every path and subsystem reached, including ones touched lightly. The
     orchestrator matches this against the sensitive-area list; an omission here is how a
     security review gets silently skipped. -->

## Parallelization

<!-- Exactly one of: "Sequential." (the default) or "Parallelizable:" followed by named, disjoint
     file sets, one per track — only if no two tracks share a file and none needs another's output. -->

## Verification

### Per step (targeted)

<!-- Per step: the exact command(s) running only the tests that cover the files that step touches
     or adds. Never the full suite here, and never a command listed in the Final gate unchanged: use its
     filtered form (`--only <items>` or the repo's equivalent). Flaky-prone (async/timer/browser) tests
     added or touched: re-run more than once, the number by cost and history; a failure is fixed at its
     cause, never re-run until green. -->

### Final gate (once, alongside review)

<!-- Exact full-suite, lint and build commands, run once after the last step via `orch:executor` (one
     clean run), plus any manual check automation can't cover. Optional: split it into `lane <name>:`
     lines for commands that share no service, port or database; `orch:executor` runs the lanes together
     and reports each. -->

## Risks and unknowns

<!-- What could invalidate this plan, and what the implementer must stop and report on rather
     than improvise around. -->

<!-- Revisions: never edit the sections above after approval. Append below, one per revision:

## Revision N — <UTC date>
- trigger: implementer blocker | user feedback at the gate | review
- what broke or changed: ...
- changes: which steps/decisions are superseded, and their replacements
-->
