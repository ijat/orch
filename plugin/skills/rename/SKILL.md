---
name: rename
description: Rename or move a project folder and everything orch keeps about it (git worktrees, agent docs, task folders, records, Claude's chat history). Use when the user says "/orch:rename" or asks to rename or move a project or its folder, also one they already renamed by hand. Not for renaming files, branches or tasks.
---

# orch:rename

1. **Preview**, which changes nothing: `orch rename <old folder> <new name or path>`. A folder already renamed by
   hand takes the same line.
2. **Before `--apply`, write the user a short summary**, every time: what changes, and what stays for them to do (the
   "Do by hand" and "Note" lines). It is a message, not a question; never apply without having written it.
3. **Then apply** with `--apply` added, without waiting, when they asked for the rename and nothing is refused.
   Report the "Checked" lines. If it stops, run the same command again.
4. **On a refusal**, pass on the reason and stop. Never work around it with `mv`, git or edits of orch's files.
5. Add `--keep-sessions` only when the user says the named session is idle.
6. **Undo:** `orch rename <new folder> <old folder> --apply`. A link left at the old path for a running session goes
   away by itself after that session ends (`orch rename --clean` removes it at once).
