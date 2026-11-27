"""orch project-agents: the verbs over the project-agent store (pa_store.py).

    orch project-agents status [ID]     one line per record
    orch project-agents list --json     every record, with what is derived from it

`list` adds what Claude Code's session files say (sessionfacts.py): "sessions" is `ok` or `unknown`, each agent is
live or not (null when unknown) and `twin` or not, and "unmanaged" lists the live sessions that are no agent's.
Neither verb calls a terminal.
"""
import json

from . import pa_store, sessionfacts
from .paths import OrchError


def _derived(rec, facts, live):
    return {"shown": pa_store.shown_state(rec), "twin": rec["session_id"] in facts.twins,
            "live": rec["session_id"] in live if facts.state == sessionfacts.OK else None,
            "close_blocked": rec.get("close_blocked")}


def cmd_list(ns):
    records, unreadable = pa_store.load_records()
    facts = sessionfacts.read()
    live = {entry.session_id for entry in facts.live}
    agents = [dict(records[i], derived=_derived(records[i], facts, live)) for i in sorted(records)]
    print(json.dumps({"v": 1, "sessions": facts.state, "agents": agents,
                      "unmanaged": sessionfacts.unmanaged(facts, records), "unreadable": unreadable},
                     separators=(",", ":")))
    return 0


def _line(rec):
    """One record as `status` shows it. The record's free text is cleaned before it reaches a terminal."""
    name = rec.get("name")
    owners = ", ".join(o["agent_id"] or o["session_id"] for o in rec["owners"])
    parts = [rec["id"], pa_store.clean_text(name) if isinstance(name, str) else "-", pa_store.shown_state(rec),
             "owners: %s" % (owners or "none")]
    blocked = rec.get("close_blocked")
    if isinstance(blocked, dict) and isinstance(blocked.get("why"), str):
        parts.append("close blocked: %s" % pa_store.clean_text(blocked["why"]))
    return "  ".join(parts)


def cmd_status(ns):
    if ns.id is not None:
        rec = pa_store.load_record(ns.id)
        if rec is None:
            raise OrchError("no readable record for %s" % ns.id, 2)
        print(_line(rec))
        return 0
    records = pa_store.load_records()[0]
    for agent_id in sorted(records):
        print(_line(records[agent_id]))
    if not records:
        print("no project agents")
    return 0


def cmd_project_agents(ns, extra):
    return ns.verb_handler(ns)


def register(add):
    sp = add("project-agents", cmd_project_agents, "sessions orch runs in other repos: status [ID] | list --json")
    verbs = sp.add_subparsers(dest="verb", metavar="VERB", parser_class=type(sp))
    verbs.required = True

    def verb(name, handler, help_text):
        parser = verbs.add_parser(name, help=help_text, allow_abbrev=False)
        parser.set_defaults(verb_handler=handler)
        return parser

    verb("status", cmd_status, "one line per record").add_argument("id", nargs="?", default=None, metavar="ID")
    verb("list", cmd_list, "every record as JSON").add_argument("--json", action="store_true", required=True)
