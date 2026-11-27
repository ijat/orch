# Questions: <task-slug>

<!-- Written by `orch ask`, resolved by `orch answer`; read by `orch checkpoint`, `orch show`, `orch resume`
     and every brief. One block per question, ids are never reused:

     ## Q<n> — <question text, one line>
     - status: open | answered | withdrawn | assumed
     - asked by: <role> at <UTC>
     - blocks: <step ids, comma separated> | all | none
     - reversible: yes | no | unknown
     - topic: <short title; default: the first 60 characters of the text>
     - group: <optional name that batches related questions>
     - multi: yes   (optional: several options may be picked; the answer is the labels joined by `|`)
     - options: A (recommended) :: what it does | B :: what it does | C !! why it cannot be explained
     - show if: [{"q": 7, "any": ["A"]}]   (optional, `orch ask --show-if`: one-line JSON; asked only when every
                    condition holds, each naming an earlier question and the labels that call for this one)
     - answer: <text> (<UTC>)
     - via: pane   (optional: written by `orch answers --via pane` or `orch answer --change --via pane` when the user
                    answered in orch-pane; the escalation guard accepts such an answer as the user's words. A change
                    without it removes the line. Never written for `assumed`.)
     - old answers: [{"answer": "B", "at": "<UTC>", "via": "pane" or null, "until": "<UTC>"}]   (optional: one-line
                    JSON list, oldest first, of replaced answers, written by `orch answer --change`; one a change took
                    back also has "void": "Q<n> changed", and its question is open again)
     - changed: <UTC>   (optional: the last `--change` of this answer; `orch checkpoint` lists it)

     An open question is also, derived on every read and never stored: shown; hidden (it waits on an earlier answer;
     its steps stay blocked); or not needed (an earlier answer went another way; it blocks nothing).

     Each option is `Label :: explanation` or `Label !! reason` (3+ words, never filler); a recommended option
     and every option of a `reversible: no` question are explained (`::`), never given a reason. Old files with
     bare options still read.

     `assumed` = a reversible decision taken without asking (`--assume` on `orch ask`); it is journaled
     (`assumed_decision`) and listed in the final digest. Edit through the CLI; fallback by hand. -->
