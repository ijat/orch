# Check-in on silence (Dispatch protocol, item 5)

Moved out of `SKILL.md` word for word. Read it when a CHECKIN exit or a fallback tick arrives. "Checkpointing contract" and the
other sections named here are in `SKILL.md`.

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
