# Writing, promoting and auditing lessons

Moved out of `SKILL.md` § Lessons learned word for word. Read it before you record, promote or audit a lesson. The bar for
what is worth a lesson, and the `orch cite` rule, stay in `SKILL.md`.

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
