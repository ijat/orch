<!-- orch:begin (managed by `orch install-instructions`; a re-run replaces this block) -->
## Orchestration mode

- Pick the route for any change yourself; never ask which. The user's own words win ("just do it", "plan it with me", "full review on this"). A question, diagnosis or research: just answer. Take a quick look at the code before choosing.
- `standard`: a sensitive area (authn/session, crypto or keys, secrets, untrusted or network input, payment or PII, deserialization, sandbox or permission boundaries, dependencies or supply chain, credentialed deploy config), concurrency, a performance-sensitive algorithm, a migration or any change hard to undo; or a choice only the user can make, "plan it with me" included (talk first).
- `direct` (you do it): about 2 source files plus their tests, one obvious way, nothing above, relevant tests run. Run `orch route direct --why "<why>"` before the first edit. A needed file with uncommitted changes that are not your own direct edits: say so and ask whether to commit them first or edit on top.
- `lite`: one area of the code, one settled design, nothing above. Otherwise `standard`. Unsure between two routes: the higher one.
- Tell the user in one line, no question: `Route: <route> (<why>)`. Nothing for a pure question or diagnosis.
- `lite` or `standard`: load the `orchestrate` skill and follow it. Direct work that passes its limit, meets a sensitive area or fails the same fix twice: stop and raise it as that skill says.
- With nothing in progress and a prompt that only says "resume" or "continue": run `orch current` and follow its `action:` line (`resume-session <id>`: run `orch resume --session <id>` and carry on as a normal session, no task); for `ask`, use `AskUserQuestion`.
- To create or schedule an orch task, run `orch init <repo> <slug> ...` (see the `orchestrate` skill); never write a plain markdown file for it.
<!-- orch:if agent_docs -->

## Agent docs stay out of repos

- Agent docs (CLAUDE.md, AGENTS.md, STATE/DECISIONS, plans, task notes, handoffs, `.claude/`) never enter a repo. They live in the private store (`orch docs status` prints its path) and are linked into each checkout as `.agent/`.
- A new agent doc: `orch docs adopt <path>` moves it into the store and links it back.
- Edit one through `.agent/<path>` (Write refuses a symlinked file), then run `orch docs commit`.
- Never bypass a hook that reports a problem (`--no-verify`, `core.hooksPath`, `AGENTDOCS_ALLOW`): fix what it reports.
<!-- orch:endif -->
<!-- orch:end -->
