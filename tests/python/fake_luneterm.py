"""A stand-in for `luneterm ctl`: control protocol 1 as amended, over a JSON state file. The test base copies it to a
temp dir under this Python's `#!` line. It never opens a tab or runs a program.

State (FAKE_LUNETERM_STATE, required; without a readable file there is no running app, exit 4):
    {"instance": "<token>", "next_id": 2, "tabs": [{"id", "origin", "group", "title", "cwd", "active", "pid",
     "input_idle_ms", "argv"}]}
`tab list` prints the entries as they are (all but "argv"), so a test can hand it a malformed one. An app with no tab
left has quit (exit 4).

FAKE_LUNETERM_LOG      each call's argument list, appended as one JSON line
FAKE_LUNETERM_TIMES    each call's {"ppid", "argv", "start", "end"} (time.time() as it began and as it answered),
                       appended as one JSON line when the call ends
FAKE_LUNETERM_CONTROL  "off": every command but `status` exits 3
FAKE_LUNETERM_DELAY    seconds slept before the call acts
FAKE_LUNETERM_HUP_PARENT  set: a `tab close` hangs up the process that called it (as a closing tab hangs up its own
                       shell's children), after acting and before it answers
FAKE_LUNETERM_BAD      exit:<n>   fail with exit n and a two-line stderr
                       duplicate | two | array | text | empty | non-utf8 | huge | bool-id | other-id | instance
                                  act, then print the answer spoiled that way
"""
import json
import os
import re
import signal
import sys
import time
import unicodedata

INSTANCE_RE = re.compile(r"[A-Za-z0-9_-]{8,64}")
BIDI = [0x061C, 0x200E, 0x200F] + list(range(0x202A, 0x202F)) + list(range(0x2066, 0x206A))
LISTED = ("id", "origin", "group", "title", "cwd", "active", "pid", "input_idle_ms")
ID_KEYS = ("id", "closed", "focused")


class Fail(Exception):
    def __init__(self, code, reason):
        Exception.__init__(self, reason)
        self.code = code


def usage(reason="bad usage"):
    raise Fail(2, reason)


def name_arg(text, cap):
    if not 1 <= len(text) <= cap or text != text.strip() or any(
            ord(c) in BIDI or unicodedata.category(c) in ("Cc", "Zl", "Zp", "Cs") for c in text):
        usage("bad name")
    return text


def id_arg(text):
    if not re.fullmatch(r"0|[1-9][0-9]{0,19}", text) or int(text) >= 2 ** 64:
        usage("bad id")
    return int(text)


def parse(words):
    """(command, its arguments) of the words after `ctl`; exit 2 for anything the protocol does not have."""
    if words == ["status"]:
        return "status", {}
    if len(words) < 2 or words[0] != "tab":
        usage()
    command, rest = words[1], words[2:]
    if command == "list" and not rest:
        return command, {}
    if command == "new":
        program = None
        if "--" in rest:
            cut = rest.index("--")
            rest, program = rest[:cut], rest[cut + 1:]
            if not program or len(program) > 256 or sum(len(w.encode("utf-8")) for w in program) > 64 * 1024:
                usage("bad program")
            if program[0].rstrip(". ").lower().endswith((".bat", ".cmd")):
                usage("batch file")
        args = {"program": program}
        while rest:
            option = rest.pop(0)
            if option not in ("--cwd", "--group", "--title", "--focus") or option in args:
                usage("unknown or repeated option")
            if option == "--focus":
                args[option] = True
            elif not rest:
                usage("missing value")
            else:
                args[option] = rest.pop(0)
        cwd = args.get("--cwd")
        if cwd is None or not os.path.isabs(cwd) or not os.path.isdir(cwd):
            usage("--cwd is not an absolute existing directory")
        for option, cap in (("--group", 64), ("--title", 128)):
            if option in args:
                name_arg(args[option], cap)
        return command, args
    if command == "close" and rest:
        if rest[1:] not in ([], ["--any-origin"]):
            usage("unknown or repeated option")
        return command, {"id": id_arg(rest[0]), "any_origin": bool(rest[1:])}
    if command in ("focus", "ungroup") and len(rest) == 1:
        return command, {"id": id_arg(rest[0])}
    if command == "group" and len(rest) == 2:
        return command, {"id": id_arg(rest[0]), "name": name_arg(rest[1], 64)}
    usage()


def act(state, command, args):
    """Change `state` as the command does and return what it prints."""
    tabs = state["tabs"]
    if command == "list":
        return {"instance": state["instance"],
                "tabs": [{k: t[k] for k in LISTED if k in t} if isinstance(t, dict) else t for t in tabs]}
    if command == "new":
        known = [t["id"] for t in tabs if isinstance(t, dict) and type(t.get("id")) is int]
        tab_id = max([state.get("next_id", 1)] + [i + 1 for i in known])
        state["next_id"] = tab_id + 1
        program, group = args["program"], args.get("--group")
        focus = "--focus" in args
        if focus:
            for t in tabs:
                t["active"] = False
        tab = {"id": tab_id, "origin": "control", "group": group, "cwd": args["--cwd"], "active": focus,
               "title": args.get("--title") or os.path.basename(program[0] if program else "shell"),
               "pid": 40000 + tab_id, "input_idle_ms": None, "argv": program}
        peers = [n for n, t in enumerate(tabs) if group is not None and t.get("group") == group]
        tabs.insert(peers[-1] + 1 if peers else len(tabs), tab)
        return {"id": tab_id}
    found = [t for t in tabs if isinstance(t, dict) and t.get("id") == args["id"]]
    if not found:
        raise Fail(5, "no such tab")
    tab = found[0]
    if command == "close":
        if tab.get("origin") != "control" and not args["any_origin"]:
            raise Fail(6, "the tab was not created through ctl")
        tabs.remove(tab)
        if tab.get("active") and tabs:
            tabs[-1]["active"] = True
        return {"closed": args["id"]}
    if command == "focus":
        for t in tabs:
            t["active"] = t is tab
        return {"focused": args["id"]}
    tab["group"] = args.get("name")
    return {"id": args["id"], "group": tab["group"]}


def run(words):
    command, args = parse(words)
    path = os.environ.get("FAKE_LUNETERM_STATE")
    if not path or not os.path.isfile(path):
        raise Fail(4, "no running Luneterm could be reached")
    with open(path + ".lock", "ab") as lock:    # concurrent calls change the state one at a time
        if os.name != "nt":    # the tests that run calls at once are POSIX only (D18)
            import fcntl
            fcntl.flock(lock, fcntl.LOCK_EX)
        with open(path, encoding="utf-8") as fh:
            state = json.load(fh)
        wanted = os.environ.get("LUNETERM_INSTANCE")
        if not state["tabs"] or (wanted and (not INSTANCE_RE.fullmatch(wanted) or wanted != state["instance"])):
            raise Fail(4, "no running Luneterm could be reached")
        control = "off" if os.environ.get("FAKE_LUNETERM_CONTROL") == "off" else "on"
        if command == "status":
            return {"protocol": 1, "version": "0.0-fake", "instance": state["instance"], "control": control}
        if control == "off":
            raise Fail(3, "tab control is turned off")
        out = act(state, command, args)
        if command != "list":
            with open(path + ".new", "w", encoding="utf-8", newline="\n") as fh:
                json.dump(state, fh)
            os.replace(path + ".new", path)
        return out


def spoil(out, how):
    """The answer's bytes, made wrong in the way `how` names."""
    if how == "bool-id":
        for tab in out.get("tabs", []):
            tab["id"] = True
        out.update({k: True for k in ID_KEYS if k in out})
    elif how == "other-id":
        out.update({k: out[k] + 1000 for k in ID_KEYS if k in out})
    elif how == "instance":
        out["instance"] = "another-instance-0002"
    text = json.dumps(out, separators=(",", ":"))
    if how == "duplicate":
        key = next(iter(out))
        text = "{%s:%s,%s" % (json.dumps(key), json.dumps(out[key]), text[1:])
    elif how == "two":
        text = text + "\n" + text
    elif how == "array":
        text = "[%s]" % text
    elif how == "text":
        text = "ok"
    elif how == "empty":
        return b""
    elif how == "non-utf8":
        return text[:-1].encode("utf-8") + b',"extra":"\xff"}\n'
    elif how == "huge":
        text = text + " " * (1 << 20)
    return (text + "\n").encode("utf-8")


def main(argv):
    start = time.time()
    try:
        return answer(argv)
    finally:
        times = os.environ.get("FAKE_LUNETERM_TIMES")
        if times:
            sys.stdout.flush()
            line = {"ppid": os.getppid(), "argv": argv, "start": start, "end": time.time()}
            with open(times, "ab") as fh:
                fh.write((json.dumps(line) + "\n").encode("utf-8"))


def answer(argv):
    log = os.environ.get("FAKE_LUNETERM_LOG")
    if log:
        with open(log, "ab") as fh:
            fh.write((json.dumps(argv) + "\n").encode("utf-8"))
    time.sleep(float(os.environ.get("FAKE_LUNETERM_DELAY") or 0))
    bad = os.environ.get("FAKE_LUNETERM_BAD") or ""
    try:
        if bad.startswith("exit:"):
            sys.stderr.write("luneterm: made\x1b[31m to fail %s\nsecond line\n" % ("x" * 400))
            return int(bad[len("exit:"):])
        if argv[:1] != ["ctl"]:
            usage()
        answer_bytes = spoil(run(argv[1:]), bad)
        if (os.environ.get("FAKE_LUNETERM_HUP_PARENT") and argv[:3] == ["ctl", "tab", "close"]
                and hasattr(signal, "SIGHUP")):
            os.kill(os.getppid(), signal.SIGHUP)
            time.sleep(0.3)
        sys.stdout.buffer.write(answer_bytes)
        return 0
    except Fail as exc:
        sys.stderr.write("luneterm: %s\n" % exc)
        return exc.code


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
