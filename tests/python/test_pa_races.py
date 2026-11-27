"""R8: two `orch project-agents open` processes at once, through bin/orch, with a slow fake `luneterm` so the second
runs while the first is between its reservation and its tab. POSIX only (D18: the fake is a #! script)."""
import json
import os
import subprocess
import sys
import unittest

import test_project_agents as tpa
from pa_testbase import uid

from orchlib import pa_store as store

LAUNCHER = os.path.join(os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__)))),
                        "plugin", "bin", "orch")


@unittest.skipIf(os.name == "nt", "separate processes run the #! fake luneterm, which Windows cannot run")
class TestRaces(tpa.Env):
    def start(self, repo, caller, key="general"):
        env = dict(os.environ)
        env.update(self.env)
        env.update({"FAKE_LUNETERM_DELAY": "0.7", "PYTHONDONTWRITEBYTECODE": "1",
                    "FAKE_LUNETERM_TIMES": os.path.join(self.tmp, "lt-times.jsonl")})
        return subprocess.Popen([sys.executable, LAUNCHER, "project-agents", "open", repo, "--task", key,
                                 "--caller", caller], cwd=self.main, env=env, stdout=subprocess.PIPE,
                                stderr=subprocess.PIPE, encoding="utf-8", errors="replace")

    def both(self, *procs):
        out = []
        for p in procs:
            stdout, stderr = p.communicate(timeout=60)
            out.append((p.returncode, stdout, stderr))
        return out

    def assert_overlapped(self):
        """The two processes ran at once: the other process's `status` began before the `tab new` returned, so its
        phase A met a live reservation rather than a finished open (F12)."""
        with open(os.path.join(self.tmp, "lt-times.jsonl"), encoding="utf-8") as fh:
            calls = [json.loads(line) for line in fh if line.strip()]
        (new,) = [c for c in calls if c["argv"][:3] == ["ctl", "tab", "new"]]
        others = [c for c in calls if c["argv"][:2] == ["ctl", "status"]]
        (other,) = [c for c in others if c["ppid"] != new["ppid"]]    # the process that made no tab
        self.assertLess(other["start"], new["end"], "the second open started after the first tab was made: %r" % calls)

    def test_two_opens_of_one_pair_share_one_record_and_tab(self):
        first = self.start(self.proj, uid(1))
        second = self.start(self.proj, uid(2))
        results = self.both(first, second)
        self.assertEqual([r[0] for r in results], [0, 0], results)
        ids = {json.loads(r[1])["id"] for r in results}
        self.assertEqual(len(ids), 1, results)
        recs = store.load_records()[0]
        self.assertEqual(list(recs), list(ids))
        rec = recs[ids.pop()]
        self.assertEqual(sorted(o["session_id"] for o in rec["owners"]), [uid(1), uid(2)])
        self.assertEqual(len(self.calls("ctl", "tab", "new")), 1)
        self.assertIsNotNone(rec["terminal"]["tab_id"])
        self.assertEqual(self.branches(self.proj), ["pa/general"])
        self.assert_overlapped()

    def test_one_slot_left_opens_exactly_one(self):
        self.ok("setting", "set", "project_agents_max", "1")
        first = self.start(self.proj, uid(1))
        second = self.start(self.lib, uid(1))
        results = self.both(first, second)
        self.assertEqual(sorted(r[0] for r in results), [0, 3], results)
        refused = [r for r in results if r[0] == 3][0]
        self.assertIn("orch: project agent limit reached (1/1): ", refused[2])
        self.assertEqual(len(store.load_records()[0]), 1)
        self.assertEqual(len(self.calls("ctl", "tab", "new")), 1)
        self.assertEqual(sorted(self.branches(self.proj) + self.branches(self.lib)), ["pa/general"])
        self.assert_overlapped()


if __name__ == "__main__":
    unittest.main()
