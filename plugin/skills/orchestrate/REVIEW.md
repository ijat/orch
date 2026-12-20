# Review, merge and cleanup (orchestrate steps 8-11)

Moved out of `SKILL.md` word for word. Read it on reaching step 8, before you decide to skip review and before the first
`orch brief review` or `orch brief security` of a task, and again after a fresh start or compaction once the task is past step 7.
It holds the fix, check and round rules of § Review loops (the caps table and the raising rule stay in `SKILL.md`), steps 8 to 11
(the task-end paragraphs of step 11 stay in `SKILL.md`) and the Mythos security review rules. Other steps and sections named
here (step 5, step 7, § Tier selection, § Checkpoints and questions, ...) are in `SKILL.md`. Relative paths here (`templates/`,
`TIERS.md`, `LITE.md`, `PROGRAM.md`) are under the same directory as `SKILL.md`.

## Review loops: fix, check and round rules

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
      finding; any further `fable/high` pass happens only if the user picks it there. After the user's answer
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

After cycle 3 of a round with a blocker still open, **stop**: the cycle cap is never raised and you spend no pass of your own on it. Park a question (`orch ask`) whose options name the disputed or stuck finding; any further Fable pass happens only if the user picks it there. Once the user has answered (`orch answer`), `orch brief review` briefs round N+1 over the open blocker (§ Review loops, at the cap).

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
   **A red main** (the gate fails on the task branch): run every gate command to its end, also after a failure (split an `&&`
   chain, so a first failure hides no later one), and write down each failure as `<repo path>: <test or check name>` with its error
   text. Run the failing checks at the current main commit in a throwaway `git worktree add` (remove it afterwards), and compare the
   error text: a different error is a new failure. When every failure is also red there, in a file
   the branch did not touch, journal it, the lists written with `:=` (`failures`: every failure at the tip; `base_failures`: those red at main; `base_sha`: the main commit they ran on; keys in `templates/journal.md`):
   `orch journal final_gate verdict=base_red sha=<tip> base_sha=<main sha> failures:='["<path>: <name>", ...]' base_failures:='["<path>: <name>", ...]' command="<gate command>"`;
   park each failure with
   `orch follow-up --finding "<test name>" --severity should-fix --file <path> "<text>"` unless it is already there, and go on to the merge.
   Never journal `pass` with a failure named in a note. Anything the verdict does not cover (a new failure, a failure that is
   green on main, a changed or absent file, a moved main) is not `base_red`: it goes to the user as today.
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

## Mythos security review

Step 5 of `SKILL.md` holds the rule that the text below calls "the rule above".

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
