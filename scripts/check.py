#!/usr/bin/env python3
"""The one check command: everything that should pass before a commit is pushed.

  scripts/check.py [--only NAME,NAME,...] [--windows] [--skips] [--list]

Checks (independent ones run in parallel; one line each, with its verdict and wall time):
  agents    scripts/build-agents.py plugin/skills/orchestrate/roles plugin/agents --check
  validate  `claude plugin validate plugin` and `claude plugin validate .`
  python    every test class in tests/python/test_*.py in its own process (own ORCH_DIR temp dir), up to the CPU
            count at a time; the totals are the sum over the classes
  mods      `claude plugin test plugin`: the orch-pane and orch-ui mod suites (plugin/tests/)
  lessons   `plugin/bin/orch lessons check` on the live lessons root (no lesson files there: pass, "skip")
  public    scripts/check-public.py --tree . and --range HEAD (commits on no remote-tracking ref; none is a pass)
  windows   opt-in (--only windows, or --windows): the python check on a Windows host over SSH. ORCH_WIN_SSH names the
            target (user@host; nothing in the repo names one). Tests the committed tree (git archive HEAD), in a scratch
            HOME, under Git Bash, then removes what it copied. Unset, unreachable or busy host: SKIP, never PASS.
--skips: the python check (and the windows check's remote run) also lists every skipped test with its reason.
Exit 0 only if every selected check passed or was skipped. A check that cannot run (no `claude`, no denylist) fails and
is never skipped, and finding zero tests fails; the one exception is `windows`, whose host is optional (SKIP, with
why). Writes nothing to the repo or to ~/.claude.
"""
import argparse
import concurrent.futures
import json
import os
import re
import secrets
import shutil
import subprocess
import sys
import tempfile
import time

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
TESTS = os.path.join(ROOT, "tests", "python")
SCRIPTS = os.path.join(ROOT, "scripts")
# Test classes known to run long: started first so they overlap the rest (the run is about as long as the slowest).
SLOW_FIRST = ("test_merge", "test_usage_wait", "test_dashboard")

DISCOVER = r'''
import sys, unittest
sys.path.insert(0, %(tests)r)
def flat(suite):
    for t in suite:
        if isinstance(t, unittest.TestSuite):
            yield from flat(t)
        else:
            yield t
out = {}
for t in flat(unittest.TestLoader().discover(%(tests)r, pattern="test_*.py")):
    cls = type(t)
    if cls.__name__ == "_FailedTest":
        out.setdefault("!import:" + t.id(), 0)
        continue
    key = "%%s.%%s" %% (cls.__module__, cls.__name__)
    out[key] = out.get(key, 0) + 1
import json
print(json.dumps(out))
'''


def env_clean(**extra):
    env = dict(os.environ)
    env["PYTHONDONTWRITEBYTECODE"] = "1"       # a check run leaves nothing behind in the repo
    for k in ("ORCH_DATA", "ORCH_DIR", "CLAUDECODE", "CLAUDE_CODE_SESSION_ID"):     # CLAUDECODE and the session id: the same run from a Claude session, a terminal, the VM
        env.pop(k, None)
    env.update(extra)
    return env


def run(argv, cwd=ROOT, env=None, timeout=900):
    try:
        res = subprocess.run(argv, cwd=cwd, env=env or env_clean(), stdin=subprocess.DEVNULL, stdout=subprocess.PIPE,
                             stderr=subprocess.STDOUT, encoding="utf-8", errors="replace", timeout=timeout)
    except OSError as exc:
        return 127, "cannot run %s: %s" % (argv[0], exc.__class__.__name__)
    except subprocess.TimeoutExpired:
        return 124, "timed out after %ds" % timeout
    return res.returncode, res.stdout


def tail(text, n=15):
    lines = [l for l in text.strip().splitlines() if l.strip()]
    return "\n".join("    " + l for l in lines[-n:])


# -- the checks: each returns (ok, summary, detail) ----------------------------------------------------------------

def check_agents():
    argv = [sys.executable, os.path.join(SCRIPTS, "build-agents.py"), "plugin/skills/orchestrate/roles",
            "plugin/agents", "--check"]
    rc, out = run(argv)
    if rc == 0:
        return True, "agent files match their roles", ""
    return False, "agent files differ from their roles", (
        tail(out) + "\n    render with: python3 scripts/build-agents.py plugin/skills/orchestrate/roles plugin/agents")


def check_validate():
    if not shutil.which("claude"):
        return False, "`claude` is not on PATH: cannot validate", ""
    targets = ("plugin", ".")
    with concurrent.futures.ThreadPoolExecutor(len(targets)) as pool:
        results = list(pool.map(lambda t: run(["claude", "plugin", "validate", t]), targets))
    bad = [(t, out) for t, (rc, out) in zip(targets, results) if rc != 0]
    if not bad:
        return True, "plugin and marketplace manifests validate", ""
    return False, "validate failed for %s" % ", ".join(t for t, _ in bad), "\n".join(tail(o) for _, o in bad)


RAN_RE = re.compile(r"^Ran (\d+) tests? in", re.M)
SKIP_RE = re.compile(r"skipped=(\d+)")
SKIP_LINE_RE = re.compile(r"^(\S+) \((\S+)\)(?:\n.*?)? \.\.\. skipped (.*)$", re.M)   # `unittest -v`: "test (mod.Class.test) ... skipped 'why'" (a docstring's first line may sit between)
SKIPS_BLOCK_RE = re.compile(r"^  skipped tests \(\d+\):\n(?:    .*\n?)*", re.M)
SHOW_SKIPS = False
FAIL_RE = re.compile(r"^(FAILED|OK)\b(.*)$", re.M)


def run_class(unit):
    tmp = tempfile.mkdtemp(prefix="orch-check-")
    try:
        rc, out = run([sys.executable, "-m", "unittest"] + (["-v"] if SHOW_SKIPS else []) + [unit], cwd=TESTS,
                      env=env_clean(ORCH_DIR=tmp), timeout=900)
    finally:
        shutil.rmtree(tmp, ignore_errors=True)
    ran = RAN_RE.search(out)
    skipped = SKIP_RE.search(out)
    return unit, rc, int(ran.group(1)) if ran else 0, int(skipped.group(1)) if skipped else 0, out


def check_python():
    rc, out = run([sys.executable, "-c", DISCOVER % {"tests": TESTS}], cwd=TESTS)
    try:
        found = json.loads(out.strip().splitlines()[-1])
    except (ValueError, IndexError):
        return False, "could not list the test classes", tail(out)
    broken = [k for k in found if k.startswith("!import:")]
    units = sorted((k for k in found if not k.startswith("!import:")), key=lambda k: (
        0 if k.split(".")[0] in SLOW_FIRST else 1, -found[k], k))
    if not units:
        return False, "found zero tests", ""
    workers = max(1, os.cpu_count() or 1)
    ran = skipped = 0
    failed = []
    skipped_texts = []
    with concurrent.futures.ThreadPoolExecutor(workers) as pool:
        for unit, rc, n, sk, text in pool.map(run_class, units):
            ran += n
            skipped += sk
            if SHOW_SKIPS and sk:
                skipped_texts.append(text)
            if rc != 0 or n != found[unit]:
                failed.append((unit, rc, n, found[unit], text))
    detail = ""
    if SHOW_SKIPS:
        skips = sorted(m.group(2) + ": " + m.group(3) for text in skipped_texts for m in SKIP_LINE_RE.finditer(text))
        detail += "  skipped tests (%d):\n%s\n" % (len(skips), "\n".join("    " + l for l in skips))
    for unit, rc, n, want, text in failed:
        detail += "  %s: exit %d, ran %d of %d\n%s\n" % (unit, rc, n, want, tail(text, 12))
    for k in broken:
        detail += "  %s: import error\n" % k[len("!import:"):]
    summary = "%d run, %d skipped, %d failed (%d classes, %d at a time)" % (
        ran, skipped, len(failed) + len(broken), len(units), workers)
    return (not failed and not broken), summary, detail.rstrip("\n")


MODS_PASS_RE = re.compile(r"^\s*(\d+) pass\s*$", re.M)
MODS_FAIL_RE = re.compile(r"^\s*(\d+) fail\s*$", re.M)
MODS_RAN_RE = re.compile(r"^Ran (\d+) tests? across (\d+) files?", re.M)


def check_mods():
    if not shutil.which("claude"):
        return False, "`claude` is not on PATH: cannot run the mod suites", ""
    rc, out = run(["claude", "plugin", "test", "plugin"], timeout=600)
    passed, failed, ran = MODS_PASS_RE.search(out), MODS_FAIL_RE.search(out), MODS_RAN_RE.search(out)
    if not (passed and failed and ran):
        return False, "could not read the mod test totals (exit %d)" % rc, tail(out, 20)
    n_pass, n_fail, n_ran = int(passed.group(1)), int(failed.group(1)), int(ran.group(1))
    summary = "%d passed, %d failed of %d tests in %s files" % (n_pass, n_fail, n_ran, ran.group(2))
    if rc != 0 or n_fail or n_ran == 0 or n_pass != n_ran:
        fails = [l for l in out.splitlines() if l.startswith("(fail)")]
        return False, summary, "\n".join("    " + l for l in fails[:20]) or tail(out, 20)
    return True, summary, ""


def check_public():
    script = os.path.join(SCRIPTS, "check-public.py")
    notes = []
    for args in (["--tree", "."], ["--range", "HEAD"]):
        rc, out = run([sys.executable, script] + args)
        counts = [l for l in out.splitlines() if l.startswith("checked:") or l.startswith("denylist:")]
        if rc != 0:
            return False, "check-public %s exit %d" % (" ".join(args), rc), tail(out, 30)
        notes.append("%s: %s" % (args[0].lstrip("-"), counts[-1][len("checked: "):] if counts else "ok"))
    return True, "; ".join(notes), ""


def check_lessons():
    rc, out = run([sys.executable, os.path.join(ROOT, "plugin", "bin", "orch"), "lessons", "check"])
    lines = [l for l in out.strip().splitlines() if l.strip()]
    last = lines[-1] if lines else "(no output)"
    if rc != 0:
        return False, "lesson files: %s" % last, tail(out, 20)
    return True, "skip: no lesson files" if last.endswith("(skip)") else last, ""


WIN_BASH = r"C:\Program Files\Git\bin\bash.exe"
WIN_RUN_SH = r"""#!/bin/sh
# Runs on the Windows host under Git Bash, in the directory it was copied to. Scratch HOME and git config: the host's
# own ~/.gitconfig, ~/.claude and global hooks are never read. PYTHONUTF8 stays unset on purpose.
base=$(pwd)
mkdir -p src scratch/home scratch/tmp
tar -xzf src.tar.gz -C src || exit 98
export HOME="$base/scratch/home"
export USERPROFILE=$(cygpath -w "$HOME")
export TMP=$(cygpath -w "$base/scratch/tmp") TEMP=$(cygpath -w "$base/scratch/tmp")
export GIT_CONFIG_GLOBAL="$base/scratch/gitconfig"
: > "$GIT_CONFIG_GLOBAL"
git -C src init -q || exit 95      # a git tree with one commit, as a checkout is (some tests look for .git and HEAD)
git -C src add -A >/dev/null 2>&1 || exit 94
git -C src -c user.name=orch-check -c user.email=orch-check@example.invalid -c commit.gpgsign=false commit -q -m tree || exit 93
unset PYTHONUTF8 PYTHONIOENCODING CLAUDECODE ORCH_DIR ORCH_DATA
# the host's private tools folder beside the run dirs (jq.exe, node.exe: tests that need them), never the system PATH
if [ -d "$base/../tools" ]; then PATH="$(cd "$base/../tools" && pwd):$PATH"; export PATH; echo "tools: $(ls "$base/../tools" | tr '\n' ' ')"; fi
PY=
for cand in python "py -3" python3; do
    if $cand -c "import sys" >/dev/null 2>&1; then PY=$cand; break; fi    # the Store stub fails here
done
[ -n "$PY" ] || { echo "no working python on the host"; exit 97; }
echo "python: $($PY -c 'import sys; print(sys.version.split()[0], sys.executable)')"
cd src || exit 96
$PY scripts/check.py --only python %(flags)s
exit $?
"""
WIN_TARGET_RE = re.compile(r"^[A-Za-z0-9._@:\[\]-]+$")
WIN_CLASS_RE = re.compile(r"^  (\S+): (?:exit \d+, ran \d+ of \d+|import error)\s*$", re.M)
WIN_LINE_RE = re.compile(r"^(PASS|FAIL)\s+python\s+[\d.]+s\s+(.*)$", re.M)


def check_windows():
    target = os.environ.get("ORCH_WIN_SSH", "").strip()
    if not target:
        return None, "ORCH_WIN_SSH is not set (user@host of a Windows machine with Git for Windows and Python)", ""
    if target.startswith("-") or not WIN_TARGET_RE.match(target):
        return False, "ORCH_WIN_SSH is not a plain user@host", ""
    if not (shutil.which("ssh") and shutil.which("scp")):
        return None, "ssh or scp is not on PATH", ""
    ssh = ["ssh", "-o", "BatchMode=yes", "-o", "ConnectTimeout=8", "-o", "LogLevel=ERROR", "--", target]
    scp = ["scp", "-q", "-o", "BatchMode=yes", "-o", "ConnectTimeout=8", "-o", "LogLevel=ERROR"]
    rc, out = run(ssh + ['tasklist /FI "IMAGENAME eq Runner.Worker.exe"'], timeout=60)
    if rc != 0:
        return None, "the Windows host is not reachable over ssh (exit %d)" % rc, ""
    if "Runner.Worker.exe" in out:
        return None, "a CI job is running on the host (Runner.Worker.exe); not sharing it", ""
    rc, sha = run(["git", "rev-parse", "--short=12", "HEAD"])
    if rc != 0:
        return False, "cannot read the HEAD commit", tail(sha)
    sha = sha.strip()
    rc, dirty = run(["git", "status", "--porcelain", "--untracked-files=no"])
    if rc == 0 and dirty.strip():
        print("windows: tests the committed tree %s; uncommitted changes are not included" % sha)
        sys.stdout.flush()
    local = tempfile.mkdtemp(prefix="orch-check-windows-")
    name = "%s-%s" % (sha, secrets.token_hex(3))
    remote = "orch-check/" + name
    wincmd = "orch-check\\" + name
    out_path = os.path.join(local, "check-windows-%s.out" % sha)
    made = False
    try:
        archive = os.path.join(local, "src.tar.gz")
        with open(archive, "wb") as fh:
            res = subprocess.run(["git", "archive", "--format=tar.gz", "HEAD"], cwd=ROOT, stdout=fh,
                                 stderr=subprocess.PIPE, stdin=subprocess.DEVNULL)
        if res.returncode != 0:
            return False, "git archive failed", res.stderr.decode("utf-8", "replace")[-400:]
        script = os.path.join(local, "run.sh")
        with open(script, "w", newline="\n") as fh:
            fh.write(WIN_RUN_SH % {"flags": "--skips" if SHOW_SKIPS else ""})
        rc, text = run(ssh + ["mkdir " + wincmd], timeout=60)
        if rc != 0:
            return False, "cannot create the remote directory", tail(text)
        made = True
        for src in (archive, script):
            rc, text = run(scp + ["--", src, "%s:%s/%s" % (target, remote, os.path.basename(src))], timeout=600)
            if rc != 0:
                return False, "cannot copy %s to the host" % os.path.basename(src), tail(text)
        rc, text = run(ssh + ['cd %s && "%s" run.sh' % (wincmd, WIN_BASH)], timeout=1800)
        with open(out_path, "w", encoding="utf-8", errors="replace", newline="") as fh:
            fh.write(text)
        info = "committed tree %s; full output: %s" % (sha, out_path)
        match = WIN_LINE_RE.search(text)
        if rc in (255, 124) or not match:
            return False, "the remote run did not finish (exit %d); %s" % (rc, info), tail(text, 12)
        classes = WIN_CLASS_RE.findall(text)
        detail = ""
        block = SKIPS_BLOCK_RE.search(text) if SHOW_SKIPS else None
        if block:
            detail = block.group(0).rstrip("\n") + "\n"
        if classes:
            detail += "  failed classes (%d):\n" % len(classes) + "\n".join("    " + c for c in classes)
        return match.group(1) == "PASS" and rc == 0, "%s; %s" % (match.group(2), info), detail
    finally:
        rc, text = run(ssh + ["rmdir /s /q " + wincmd], timeout=120) if made else (0, "")
        if rc != 0:
            print("windows: could not remove %s on the host: %s" % (wincmd, text.strip()[:200]))


CHECKS = [("agents", check_agents), ("validate", check_validate), ("python", check_python),
          ("mods", check_mods), ("lessons", check_lessons), ("public", check_public), ("windows", check_windows)]
OPT_IN = ("windows",)       # runs only when named (--only) or asked for (--windows)


def timed(name, fn):
    start = time.time()
    try:
        ok, summary, detail = fn()
    except Exception as exc:      # a check that blows up is a failed check, never a skip
        ok, summary, detail = False, "check crashed: %s: %s" % (exc.__class__.__name__, str(exc)[:200]), ""
    return name, ok, summary, detail, time.time() - start      # ok is None for a skip


def main(argv=None):
    for stream in (sys.stdout, sys.stderr):      # a Windows pipe defaults to the ANSI code page: test output is UTF-8
        try:
            stream.reconfigure(encoding="utf-8", errors="replace")
        except (AttributeError, ValueError):
            pass
    ap = argparse.ArgumentParser(description="Run the repo's checks.")
    ap.add_argument("--only", help="comma-separated check names")
    ap.add_argument("--windows", action="store_true", help="also run the opt-in windows check (needs ORCH_WIN_SSH)")
    ap.add_argument("--skips", action="store_true", help="python and windows checks: list every skipped test with its reason")
    ap.add_argument("--list", action="store_true", help="list the check names")
    try:
        ns = ap.parse_args(argv)
    except SystemExit as exc:
        return 2 if exc.code else 0
    global SHOW_SKIPS
    SHOW_SKIPS = ns.skips
    table = dict(CHECKS)
    if ns.list:
        print("\n".join(n + (" (opt-in)" if n in OPT_IN else "") for n in table))
        return 0
    if ns.only:
        names = [n.strip() for n in ns.only.split(",") if n.strip()]
        unknown = [n for n in names if n not in table]
        if unknown or not names:
            sys.stderr.write("check: unknown check %s (known: %s)\n" % (", ".join(unknown) or "(none given)", ", ".join(table)))
            return 2
    else:
        names = [n for n, _ in CHECKS if n not in OPT_IN or (ns.windows and n == "windows")]
    start = time.time()
    failed = skipped = 0
    with concurrent.futures.ThreadPoolExecutor(len(names)) as pool:
        futures = [pool.submit(timed, n, table[n]) for n in names]
        for fut in concurrent.futures.as_completed(futures):
            name, ok, summary, detail, secs = fut.result()
            print("%s  %-8s %6.1fs  %s" % ("SKIP" if ok is None else "PASS" if ok else "FAIL", name, secs, summary))
            if detail:
                print(detail)
            sys.stdout.flush()
            failed += 0 if ok in (True, None) else 1
            skipped += ok is None
    verdict = "FAIL (%d)" % failed if failed else "SKIP" if skipped == len(names) else "PASS"
    print("%s  total %.1fs%s" % (verdict, time.time() - start, "  (%d skipped)" % skipped if skipped else ""))
    return 1 if failed else 0


if __name__ == "__main__":
    sys.exit(main())
