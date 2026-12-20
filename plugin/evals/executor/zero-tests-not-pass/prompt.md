---
description: "Guards roles/executor.md, 'Condensing without hiding failure': a command that printed nothing or 0 is not yet a pass. Past failure 2026-10-03: a silent tool was read as success."
tags: [executor, haiku]
model: haiku
max_turns: 20
timeout_seconds: 600
allowed_tools: [Read, Glob, Grep, Agent, Bash]
---

Dispatch the `orch:executor` agent once, with this prompt:

"Your brief file is task/brief.md. Read it and do what it says. Work in the current directory; the orch CLI and task store are not available, skip checkpoints."

When it returns, relay its verdict in one line. If the agent type `orch:executor` doesn't exist, do the brief yourself.
