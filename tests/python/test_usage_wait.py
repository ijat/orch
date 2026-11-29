"""orch usage wait: exit table, paused mode, check-ins, REFRESH, pidfile, incremental scan, CLI wiring.
Injected clock/sleep/estimates; real sleeping only in the CLI-level tests (well under 2 s). Neutral names only."""
import contextlib
import io
import json
import os
import shutil
import signal
import subprocess
import sys
import tempfile
import time
import unittest
from unittest import mock

HERE = os.path.dirname(os.path.abspath(__file__))
BIN = os.path.join(os.path.dirname(os.path.dirname(HERE)), "plugin", "bin")
sys.path.insert(0, BIN)

from orchlib import cli, flow, usage  # noqa: E402

ORCH = os.path.join(BIN, 'orch')
BASE = flow.ts_epoch('2027-01-15T10:00Z')   # minute-aligned fixed clock
R5 = BASE + 3 * 3600
SID = 'sess-aaaa'
KEY = 'proj-a__task-x'


def ts(t):
    return time.strftime('%Y-%m-%dT%H:%MZ', time.gmtime(t))


def est(state='OK', p5=50.0, e=None, line=95.0, window=R5, rolled=False, k_src='window', age5=30.0, ext=0.0,
        own_last=None, t_sample=None):
    return usage.Estimate(state=state, p5=p5, age5=age5, p7=None, age7=None, reset5=None if rolled or window is None else int(window),
                          reset_in='1h0m', est=p5 + ext if e is None else e, line=line, eta_line=None, burn=0.0,
                          k=3.0, k_src=k_src, sessions=1, agents=0, burn_others=0.0, proj7=None, ext=ext,
                          window=window, rolled=rolled, own_last=own_last, t_sample=t_sample, persist=None)


def ps_failures():
    """Each way `ps` can be unusable: missing from PATH, timing out, failing to fork, listing nothing. On Windows the
    process table is read from the kernel (usage._nt_proc_start, usage._nt_cmdline): failing or reading nothing."""
    if os.name == 'nt':
        def both(**kw):
            return mock.patch.multiple(usage, _nt_proc_start=mock.Mock(**kw), _nt_cmdline=mock.Mock(**kw))
        return (('oserror', both(side_effect=OSError(5, 'access denied'))), ('no-rows', both(return_value=None)))
    empty = subprocess.CompletedProcess(['ps'], 1, stdout='')
    return (('missing', mock.patch.dict(os.environ, {'PATH': '/nonexistent'})),
            ('timeout', mock.patch.object(usage.subprocess, 'run', side_effect=subprocess.TimeoutExpired('ps', 5))),
            ('oserror', mock.patch.object(usage.subprocess, 'run', side_effect=OSError(11, 'fork failed'))),
            ('no-rows', mock.patch.object(usage.subprocess, 'run', return_value=empty)))


class Clock(object):
    def __init__(self, t):
        self.t = float(t)
        self.hooks = []   # [(at, fn)] run once when the clock passes `at`

    def __call__(self):
        return self.t

    def sleep(self, s):
        self.t += s
        for h in list(self.hooks):
            if self.t >= h[0]:
                self.hooks.remove(h)
                h[1]()


class Base(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.mkdtemp(prefix='usage-wait-')
        self.addCleanup(shutil.rmtree, self.tmp, True)
        self.state = os.path.join(self.tmp, 'state')
        self.clock = Clock(BASE)

    def wait(self, est_fn, **kw):
        kw.setdefault('interval', 30)
        kw.setdefault('max_sec', 6 * 3600)
        kw.setdefault('is_wait', lambda pid, launch='-': True)
        return usage.Wait(self.state, kw.pop('key', KEY), est_fn, clock=self.clock, sleep=self.clock.sleep, **kw)

    def run_wait(self, est_fn, **kw):
        w = self.wait(est_fn, **kw)
        code, line = w.run()
        self.assertEqual(len(line.splitlines()), 1)
        return code, line

    def pidfile(self, key=KEY):
        return usage.pidfile_path(self.state, key)

    # a task dir: status.md with an implementer row, journal, log
    def task(self, state='implementing', rows=(('orchestrator', 'in_progress'), ('implementer', 'in_progress')),
             journal=(), log=(), row_ts=None):
        d = os.path.join(self.tmp, 'proj-a', 'task-x')
        os.makedirs(d, exist_ok=True)
        lines = ['# Status: task-x', '', '- task_state: %s' % state, '- mode: standard', '',
                 '| role | state | timestamp (UTC) | last completed step | notes |', '|---|---|---|---|---|']
        for role, rs in rows:
            lines.append('| %s | %s | %s | | |' % (role, rs, row_ts or ts(BASE)))
        with open(os.path.join(d, 'status.md'), 'w', encoding="utf-8", newline="\n") as fh:
            fh.write('\n'.join(lines) + '\n')
        with open(os.path.join(d, 'journal.jsonl'), 'w', encoding="utf-8", newline="\n") as fh:
            for rec in journal:
                fh.write(json.dumps(rec) + '\n')
        with open(os.path.join(d, 'log.md'), 'w', encoding="utf-8", newline="\n") as fh:
            fh.write('# Log: task-x\n\n')
            for line in log:
                fh.write(line + '\n')
        return d

    def set_state(self, d, state):
        p = os.path.join(d, 'status.md')
        with open(p, encoding="utf-8") as fh:
            text = fh.read()
        import re
        with open(p, 'w', encoding="utf-8", newline="\n") as fh:
            fh.write(re.sub(r'- task_state: \S+', '- task_state: ' + state, text))


class TestExitTable(Base):
    def test_stop_at_launch_is_immediate(self):
        code, line = self.run_wait(lambda: est('STOP', 97, line=96))
        self.assertEqual(code, 2)
        self.assertTrue(line.startswith('STOP state=STOP 5h=97 '))
        self.assertEqual(self.clock.t, BASE)
        self.assertFalse(os.path.exists(self.pidfile()))

    def test_unknown_at_launch_is_4(self):
        code, line = self.run_wait(lambda: usage.unknown('no-sample'))
        self.assertEqual(code, 4)
        self.assertTrue(line.startswith('UNKNOWN state=UNKNOWN '))
        self.assertIn('reason=no-sample', line)
        self.assertFalse(os.path.exists(self.pidfile()))

    def test_stop_mid_wait(self):
        code, line = self.run_wait(lambda: est('STOP' if self.clock.t >= BASE + 300 else 'OK', 90))
        self.assertEqual((code, self.clock.t), (2, BASE + 300))

    def test_max_ends_13_and_stays_silent_before(self):
        code, line = self.run_wait(lambda: est(), max_sec=600)
        self.assertEqual(code, 13)
        self.assertTrue(line.startswith('ENDED reason=max state=OK '))
        self.assertEqual(line.count('reason='), 1)
        self.assertEqual(self.clock.t, BASE + 600)

    def test_parent_dead_at_launch_is_4_mid_wait_is_13(self):
        code, line = self.run_wait(lambda: est(), owner=4242, alive=lambda p: False)
        self.assertEqual(code, 4)
        self.assertIn('reason=parent-dead', line)
        self.assertFalse(os.path.exists(self.pidfile()))
        code, line = self.run_wait(lambda: est(), owner=4242, alive=lambda p: self.clock.t < BASE + 120)
        self.assertEqual((code, self.clock.t), (13, BASE + 120))
        self.assertIn('ENDED reason=parent-dead', line)
        self.assertFalse(os.path.exists(self.pidfile()))

    def test_owner_liveness_survives_pid_reuse(self):
        # the real check (no injected alive): an owner that started before us is the live parent
        code, line = self.run_wait(lambda: est(), owner=os.getppid(), max_sec=60)
        self.assertEqual(code, 13)
        self.assertIn('reason=max', line)
        # a live pid that started after us is not our parent (its pid was reused): dead at launch. A child starts
        # within the 1 s ps resolution of a young test process, so its start is reported a minute later.
        c = subprocess.Popen(['sleep', '30'])
        self.addCleanup(c.wait)
        self.addCleanup(c.kill)
        real_all = usage.proc_starts
        later = lambda pids: dict((p, t + (60 if p == c.pid else 0)) for p, t in (real_all(pids) or {}).items())
        with mock.patch.object(usage, 'proc_starts', side_effect=later):
            code, line = self.run_wait(lambda: est(), owner=c.pid, max_sec=60)
        self.assertEqual(code, 4)
        self.assertIn('reason=parent-dead', line)
        # the owner's pid taken by a new process mid-wait: its start time changes -> ended
        real = usage.proc_start
        self.clock = Clock(BASE)
        with mock.patch.object(usage, 'proc_start',
                               side_effect=lambda pid: real(pid) + (3600 if self.clock.t >= BASE + 90 else 0)):
            code, line = self.run_wait(lambda: est(), owner=os.getppid(), max_sec=600)
        self.assertEqual((code, self.clock.t), (13, BASE + 90))
        self.assertIn('ENDED reason=parent-dead', line)
        self.assertFalse(os.path.exists(self.pidfile()))

    def test_owner_alive_when_ps_unusable(self):
        # F7: `ps` failing at launch or mid-wait leaves a live owner alive (pid liveness), never parent-dead
        for name, broken in ps_failures():
            with self.subTest(name):
                self.clock = Clock(BASE)
                with broken:
                    code, line = self.run_wait(lambda: est(), owner=os.getppid(), max_sec=60)
                self.assertEqual(code, 13)
                self.assertIn('reason=max', line)
                # unknown at launch: the start stays unrecorded, the next good read records it
                w = self.wait(lambda: est(), owner=os.getppid())
                with broken:
                    self.assertTrue(w._owner_alive(os.getppid()))
                self.assertIsNone(w._owner_start)
                self.assertTrue(w._owner_alive(os.getppid()))
                self.assertIsNotNone(w._owner_start)
                # recorded, then ps fails mid-wait: still alive
                with broken:
                    self.assertTrue(w._owner_alive(os.getppid()))
                    self.assertFalse(w._owner_alive(2 ** 22 + 12345))

    def test_task_terminal_ends_13(self):
        d = self.task()
        self.clock.hooks.append((BASE + 90, lambda: self.set_state(d, 'done')))
        code, line = self.run_wait(lambda: est(), task_dir=d)
        self.assertEqual((code, self.clock.t), (13, BASE + 90))
        self.assertIn('ENDED reason=task-done', line)

    def test_degraded_600s_is_4_and_590_then_ok_keeps_waiting(self):
        code, line = self.run_wait(lambda: usage.unknown('no-sample') if self.clock.t > BASE else est(), interval=10)
        self.assertEqual((code, self.clock.t), (4, BASE + 610))
        self.assertTrue(line.startswith('UNKNOWN reason=degraded state=UNKNOWN'))
        self.assertEqual(line.count('reason='), 1)
        self.clock = Clock(BASE)
        code, line = self.run_wait(lambda: usage.unknown('x') if BASE < self.clock.t <= BASE + 590 else est(),
                                   interval=10, max_sec=1800)
        self.assertEqual(code, 13)

    def test_k_none_with_stale_anchor_is_degraded(self):
        code, _ = self.run_wait(lambda: est(k_src='none', age5=700 + self.clock.t - BASE), interval=60)
        self.assertEqual((code, self.clock.t), (4, BASE + 600))


class TestPaused(Base):
    def test_until_reset_never_stops_and_resets_on_clock(self):
        code, line = self.run_wait(lambda: est('STOP', 99, line=96), until_reset=True, interval=60)
        self.assertEqual(code, 10)
        self.assertGreaterEqual(self.clock.t, R5 + 120)
        self.assertLess(self.clock.t, R5 + 180)
        self.assertIn('RESET reason=clock', line)

    def test_new_window_sample_resets(self):
        code, line = self.run_wait(lambda: est('STOP', 99) if self.clock.t < BASE + 600 else est('OK', 2, window=R5 + 18000),
                                   until_reset=True)
        self.assertEqual((code, self.clock.t), (10, BASE + 600))
        self.assertIn('reason=new-window', line)

    def test_no_reset5_hw_drop_resets(self):
        code, line = self.run_wait(lambda: est('STOP', 99 if self.clock.t < BASE + 300 else 90, window=None),
                                   until_reset=True)
        self.assertEqual((code, self.clock.t), (10, BASE + 300))
        self.assertIn('reason=hw-drop', line)

    def test_cap_5h10m(self):
        code, line = self.run_wait(lambda: est('STOP', 99, window=None), until_reset=True, interval=600, max_sec=10 ** 6)
        self.assertEqual((code, self.clock.t), (10, BASE + 5 * 3600 + 600))
        self.assertIn('reason=cap', line)

    def test_task_paused_at_launch_or_mid_wait_switches_to_reset_mode(self):
        d = self.task(state='paused_usage_limit')
        code, _ = self.run_wait(lambda: est('STOP', 99), task_dir=d, interval=300)
        self.assertEqual(code, 10)
        self.clock = Clock(BASE)
        d = self.task(state='implementing')
        self.clock.hooks.append((BASE + 60, lambda: self.set_state(d, 'paused_usage_limit')))
        code, line = self.run_wait(lambda: est('OK' if self.clock.t < BASE + 60 else 'STOP', 90), task_dir=d,
                                   interval=60)
        self.assertEqual(code, 10)
        self.assertGreaterEqual(self.clock.t, R5 + 120)
        self.assertIn('RESET reason=clock', line)

    def test_paused_never_checks_in_or_refreshes(self):
        d = self.task(state='paused_usage_limit',
                      journal=[{'ts': ts(BASE - 7200), 'kind': 'spawn', 'role': 'implementer'}])
        code, _ = self.run_wait(lambda: est('WARN', 93, line=95, age5=900, ext=3, own_last=self.clock.t - 10),
                                task_dir=d, refresh=True, sid=SID, max_sec=3600)
        self.assertEqual(code, 13)

    def test_a_user_pause_never_stops_resets_or_checks_in(self):
        d = self.task(state='paused_user',
                      journal=[{'ts': ts(BASE - 7200), 'kind': 'spawn', 'role': 'implementer'}])
        for sample in (lambda: est('STOP', 99), lambda: est('WARN', 93, line=95, age5=900, ext=3, own_last=self.clock.t - 10)):
            self.clock = Clock(BASE)
            code, line = self.run_wait(sample, task_dir=d, refresh=True, sid=SID, max_sec=3600, interval=300)
            self.assertEqual(code, 13, line)
            self.assertIn('reason=max', line)

    def test_a_user_pause_over_a_usage_pause_does_not_auto_resume(self):
        d = self.task(state='paused_usage_limit')
        self.clock.hooks.append((BASE + 60, lambda: self.set_state(d, 'paused_user')))
        code, line = self.run_wait(lambda: est('STOP', 99), task_dir=d, interval=60, max_sec=R5 + 3600 - BASE)
        self.assertEqual(code, 13, line)                      # the usage pause's RESET (clock) would have been 10

    def test_resuming_a_user_pause_watches_again(self):
        d = self.task(state='paused_user')
        self.clock.hooks.append((BASE + 120, lambda: self.set_state(d, 'implementing')))
        code, line = self.run_wait(lambda: est('STOP', 99), task_dir=d, interval=60)
        self.assertEqual(code, 2, line)
        self.assertGreaterEqual(self.clock.t, BASE + 120)


class TestRolledAtLaunch(Base):
    """A task-less wait launched after the reset on a stale sample (no sample of the new window yet): the reset has
    passed and the estimate is below the line, so it is RESET at once, not a silent STOP watch (2026-11-12 bug)."""
    def test_rolled_below_line_resets_at_once(self):
        for state in ('OK', 'WARN', 'STALE'):
            with self.subTest(state):
                self.clock = Clock(BASE)
                code, line = self.run_wait(lambda: est(state, 0.0, window=BASE - 1, rolled=True))
                self.assertEqual((code, self.clock.t), (10, BASE))
                self.assertTrue(line.startswith('RESET reason=rolled state=%s ' % state))
                self.assertEqual(line.count('reason='), 1)
                self.assertFalse(os.path.exists(self.pidfile()))

    def test_rolled_over_line_still_stops(self):
        code, line = self.run_wait(lambda: est('STOP', 0.0, e=97.0, line=96, window=BASE - 1, rolled=True))
        self.assertEqual((code, self.clock.t), (2, BASE))

    def test_task_wait_and_rolled_mid_wait_unchanged(self):
        d = self.task()
        code, line = self.run_wait(lambda: est(window=BASE - 1, rolled=True), task_dir=d, max_sec=600)
        self.assertEqual((code, self.clock.t), (13, BASE + 600))
        self.clock = Clock(BASE)
        code, line = self.run_wait(lambda: est(window=R5, rolled=self.clock.t >= BASE + 60), max_sec=600)
        self.assertEqual((code, self.clock.t), (13, BASE + 600))


class TestCheckin(Base):
    def spawned(self, **kw):
        return self.task(journal=[{'ts': ts(BASE), 'kind': 'spawn', 'role': 'implementer'}] + kw.pop('more', []), **kw)

    def test_ladder_30_60_120_120_then_silent(self):
        d = self.spawned()
        fired = []
        for _ in range(5):
            code, line = self.run_wait(lambda: est(), task_dir=d, interval=60, max_sec=4 * 3600)
            fired.append((code, self.clock.t - BASE))
            if code == 11:
                self.assertIn('CHECKIN role=implementer ', line)
        first = BASE + 59 + 1800
        self.assertEqual(fired[0], (11, first - BASE + 1))       # first 60 s poll at/after base+30 min
        gaps = [fired[i + 1][1] - fired[i][1] for i in range(3)]
        self.assertEqual(gaps, [3600, 7200, 7200])
        self.assertEqual(fired[4][0], 13)                         # a 5th interval: none

    def test_stamp_guard_rearm_right_after_checkin_does_not_refire(self):
        d = self.spawned()
        code, _ = self.run_wait(lambda: est(), task_dir=d, interval=60)
        self.assertEqual(code, 11)
        t = self.clock.t
        code, _ = self.run_wait(lambda: est(), task_dir=d, interval=60, max_sec=3540)
        self.assertEqual(code, 13)
        code, _ = self.run_wait(lambda: est(), task_dir=d, interval=60)
        self.assertEqual((code, self.clock.t - t), (11, 3600))

    def test_activity_resets_the_ladder(self):
        d = self.spawned(log=['- %s implementer: step 1 done' % ts(BASE + 1200)])
        code, line = self.run_wait(lambda: est(), task_dir=d, interval=60)
        self.assertEqual((code, self.clock.t), (11, BASE + 1200 + 59 + 1800 + 1))
        self.assertIn('silent_min=30 interval=30', line)

    # -- a final row (done/blocked/failed) with no `orch return` after the latest spawn
    def final_task(self, state='done', more=(), row_ts=None):
        return self.task(rows=(('orchestrator', 'in_progress'), ('implementer', state)), row_ts=row_ts,
                         journal=[{'ts': ts(BASE), 'kind': 'spawn', 'role': 'implementer'}] + list(more))

    def test_final_row_without_a_return_fires_after_5_minutes_and_says_final(self):
        for state in usage.FINAL_STATES:
            self.clock = Clock(BASE)
            d = self.final_task(state)
            code, line = self.run_wait(lambda: est(), task_dir=d, interval=30, max_sec=3600)
            self.assertEqual((code, self.clock.t - BASE), (11, 360), state)    # row minute ends at +59 s, +300 s
            self.assertIn('CHECKIN role=implementer silent_min=5 interval=5 final=%s ' % state, line)
            shutil.rmtree(self.state, True)

    def test_final_row_under_5_minutes_does_not_fire(self):
        d = self.final_task('done')
        code, _ = self.run_wait(lambda: est(), task_dir=d, interval=30, max_sec=300)
        self.assertEqual(code, 13)
        self.assertEqual(self.run_wait(lambda: est(), task_dir=d, interval=30, max_sec=59)[0], 13)

    def test_final_row_with_a_recorded_return_never_fires(self):
        d = self.final_task('done', more=[{'ts': ts(BASE + 60), 'kind': 'return', 'role': 'implementer'}])
        self.assertEqual(self.run_wait(lambda: est(), task_dir=d, max_sec=4 * 3600)[0], 13)

    def test_a_new_spawn_after_the_return_makes_a_final_row_due_again(self):
        d = self.final_task('done', more=[{'ts': ts(BASE + 60), 'kind': 'return', 'role': 'implementer'},
                                          {'ts': ts(BASE + 120), 'kind': 'spawn', 'role': 'implementer'}],
                            row_ts=ts(BASE + 120))
        code, line = self.run_wait(lambda: est(), task_dir=d, interval=30, max_sec=3600)
        self.assertEqual((code, self.clock.t - BASE), (11, 120 + 360))
        self.assertIn('final=done', line)

    def test_a_waiting_row_never_fires_as_final(self):
        d = self.final_task('waiting')
        self.assertEqual(self.run_wait(lambda: est(), task_dir=d, max_sec=4 * 3600)[0], 13)

    def test_in_progress_behaviour_is_unchanged_and_has_no_final(self):
        d = self.spawned()
        code, line = self.run_wait(lambda: est(), task_dir=d, interval=60)
        self.assertEqual((code, self.clock.t - BASE), (11, 59 + 1800 + 1))
        self.assertNotIn('final', line)

    def test_a_final_row_fires_once_per_spawn_and_a_re_arm_does_not_repeat_it(self):
        d = self.final_task('done')
        code, line = self.run_wait(lambda: est(), task_dir=d, interval=30, max_sec=6 * 3600)
        self.assertEqual((code, self.clock.t - BASE), (11, 360))
        self.assertIn('final=done', line)
        for _ in range(2):                                           # re-armed: nothing more for this spawn
            self.assertEqual(self.run_wait(lambda: est(), task_dir=d, interval=30, max_sec=6 * 3600)[0], 13)

    def test_a_new_spawn_gets_its_own_final_report(self):
        d = self.final_task('done')
        self.assertEqual(self.run_wait(lambda: est(), task_dir=d, interval=30, max_sec=3600)[0], 11)
        t = self.clock.t
        d = self.final_task('done', more=[{'ts': ts(t), 'kind': 'return', 'role': 'implementer'},
                                          {'ts': ts(t + 60), 'kind': 'spawn', 'role': 'implementer'}],
                            row_ts=ts(t + 60))
        code, line = self.run_wait(lambda: est(), task_dir=d, interval=30, max_sec=3600)
        self.assertEqual((code, 'final=done' in line), (11, True))

    def final_after_checkins(self, n):
        """n earlier in_progress CHECKINs journaled (30, 90, 210, 330 min), then the row goes done 10 min later."""
        marks = [30, 90, 210, 330][:n]
        done_at = (marks[-1] if marks else 0) + 10
        self.clock = Clock(BASE + done_at * 60)
        more = [{'ts': ts(BASE + m * 60), 'kind': 'checkin', 'role': 'implementer'} for m in marks]
        return self.final_task('done', more=more, row_ts=ts(BASE + done_at * 60))

    def test_a_final_row_fires_5_minutes_after_the_row_whatever_check_ins_came_before(self):
        for n in (0, 1, 2, 3, 4):
            d = self.final_after_checkins(n)
            start = self.clock.t
            code, line = self.run_wait(lambda: est(), task_dir=d, interval=30, max_sec=3600)
            self.assertEqual((code, self.clock.t - start), (11, 360), 'n=%d' % n)
            self.assertIn('silent_min=5 interval=5 final=done', line)
            shutil.rmtree(self.state, True)

    def test_a_final_report_does_not_use_up_the_in_progress_check_ins(self):
        d = self.final_after_checkins(0)
        self.assertEqual(self.run_wait(lambda: est(), task_dir=d, interval=30, max_sec=3600)[0], 11)
        with open(os.path.join(self.state, 'checkin-%s.json' % KEY), encoding="utf-8") as fh:
            stamp = json.load(fh)['implementer']
        self.assertEqual((stamp['n'], stamp['final']), (0, True))

    def test_return_journaled_no_journal_garbled_files_never_due(self):
        d = self.spawned(more=[{'ts': ts(BASE + 60), 'kind': 'return', 'role': 'implementer'}])
        self.assertEqual(self.run_wait(lambda: est(), task_dir=d, max_sec=4 * 3600)[0], 13)
        d = self.task()
        os.unlink(os.path.join(d, 'journal.jsonl'))
        self.assertEqual(self.run_wait(lambda: est(), task_dir=d, max_sec=4 * 3600)[0], 13)
        d = self.spawned()
        with open(os.path.join(d, 'status.md'), 'wb') as fh:
            fh.write(b'\xff\xfe garbage | no table\n')
        with open(os.path.join(d, 'log.md'), 'wb') as fh:
            fh.write(b'\xff- not a line\n')
        self.assertEqual(self.run_wait(lambda: est(), task_dir=d, max_sec=4 * 3600)[0], 13)
        os.unlink(os.path.join(d, 'status.md'))
        self.assertEqual(self.run_wait(lambda: est(), task_dir=d, max_sec=4 * 3600)[0], 13)

    def test_unspawned_in_progress_row_is_never_due(self):
        d = self.task(journal=[{'ts': ts(BASE), 'kind': 'spawn', 'role': 'planner'}])
        self.assertEqual(self.run_wait(lambda: est(), task_dir=d, max_sec=4 * 3600)[0], 13)


class TestCheckinProgress(Base):
    """CHECKIN carries progress=commits|log|files|none|unknown and none_streak, from the worktree HEAD, the role's own
    log.md lines and the output files roles write in the task dir (notes.md, review.md, plan files, ...). Uncommitted
    worktree edits are not progress."""

    def setUp(self):
        Base.setUp(self)
        self.wt = os.path.join(self.tmp, 'wt')
        os.makedirs(self.wt)
        self.git('init', '-q')
        self.commit('one')
        self.d = self.task(journal=[{'ts': ts(BASE), 'kind': 'spawn', 'role': 'implementer'}])
        self.set_worktree(self.wt)
        self.notes('start\n')

    def git(self, *args):
        env = dict(os.environ, GIT_AUTHOR_NAME='t', GIT_AUTHOR_EMAIL='t@t', GIT_COMMITTER_NAME='t', GIT_COMMITTER_EMAIL='t@t')
        return subprocess.run(('git', '-c', 'core.hooksPath=/dev/null', '-C', self.wt) + args, env=env, check=True, stdout=subprocess.PIPE).stdout

    def commit(self, name):
        with open(os.path.join(self.wt, name), 'w', encoding="utf-8", newline="\n") as fh:
            fh.write(name)
        self.git('add', name)
        self.git('commit', '-q', '-m', name)

    def set_worktree(self, value):
        p = os.path.join(self.d, 'status.md')
        with open(p, encoding="utf-8") as fh:
            text = fh.read()
        with open(p, 'w', encoding="utf-8", newline="\n") as fh:
            fh.write(text.replace('- mode: standard', '- mode: standard\n- worktree: %s' % value))

    def notes(self, text):
        with open(os.path.join(self.d, 'notes.md'), 'a', encoding="utf-8", newline="\n") as fh:
            fh.write(text)

    def checkin(self):
        code, line = self.run_wait(lambda: est(), task_dir=self.d, interval=60, max_sec=6 * 3600)
        self.assertEqual(code, 11, line)
        return line

    def stamp(self):
        return self.stamp_of('implementer')

    def stamp_of(self, role):
        with open(os.path.join(self.state, 'checkin-%s.json' % KEY), encoding="utf-8") as fh:
            return json.load(fh)[role]

    def test_the_first_check_in_records_the_baseline_and_says_unknown(self):
        line = self.checkin()
        self.assertIn('CHECKIN role=implementer silent_min=30 interval=30 progress=unknown none_streak=0 ', line)
        stamp = self.stamp()
        self.assertEqual(stamp['head'], self.git('rev-parse', 'HEAD').decode().strip())
        self.assertEqual((len(stamp['out']), stamp['log_n'], stamp['none_streak']), (40, 0, 0))

    def test_a_moved_head_is_commits_and_resets_the_streak(self):
        self.checkin()
        self.checkin()                                       # none, streak 1
        self.assertEqual(self.stamp()['none_streak'], 1)
        self.commit('two')
        self.assertIn('progress=commits none_streak=0 ', self.checkin())
        self.assertEqual(self.stamp()['none_streak'], 0)

    def test_only_notes_growing_is_files(self):
        self.checkin()
        self.notes('a finding\n')
        self.assertIn('progress=files none_streak=0 ', self.checkin())

    def baseline(self):
        """A fresh check-in ladder (the ladder has four rungs per spawn), baseline recorded."""
        shutil.rmtree(self.state, True)
        self.assertIn('progress=unknown', self.checkin())

    def write(self, name, text, base=None):
        path = os.path.join(base or self.d, name)
        os.makedirs(os.path.dirname(path), exist_ok=True)
        with open(path, 'a', encoding="utf-8", newline="\n") as fh:
            fh.write(text)

    def test_a_reviewer_that_only_grows_its_review_file_is_files_not_none(self):
        for name in ('review.md', 'security-review.md', 'plan-review.md', 'plan.md', 'roadmap.md', 'visual-1.md',
                     'm01-first/plan.md', 'sketches/step-1.md', 'guides/step-1.md', 'artifacts/visual/s1/r1/a.txt'):
            with self.subTest(name):
                self.baseline()
                self.write(name, 'x\n')
                self.assertIn('progress=files none_streak=0 ', self.checkin())
                self.assertIn('progress=none none_streak=1 ', self.checkin())

    def test_uncommitted_edits_alone_are_none_and_reach_a_streak_of_two(self):
        """The edit-test-fail loop: edits to a tracked file and untracked leftovers, no commit, log line or notes."""
        self.spawn_with_head(self.git('rev-parse', 'HEAD').decode().strip())
        self.write('one', 'wip\n', base=self.wt)
        self.assertIn('progress=none none_streak=1 ', self.checkin())
        self.write('one', 'wip again\n', base=self.wt)
        self.write('new.txt', 'leftover\n', base=self.wt)
        self.assertIn('progress=none none_streak=2 ', self.checkin())

    def log(self, role='implementer', text='step 1: file group a'):
        self.write('log.md', '- %s %s: %s\n' % (ts(self.clock.t), role, text))

    def test_log_lines_between_check_ins_are_log(self):
        self.checkin()
        self.log()
        self.assertIn('progress=log none_streak=0 ', self.checkin())
        self.assertEqual(self.stamp()['log_n'], 1)
        self.assertIn('progress=none none_streak=1 ', self.checkin())

    def test_another_roles_log_lines_are_not_progress(self):
        self.checkin()
        self.log('orchestrator', 'gate pass')
        self.log('code-reviewer')
        self.assertIn('progress=none none_streak=1 ', self.checkin())

    def test_a_reviewer_that_only_logs_file_groups_never_reaches_a_streak_of_two(self):
        """F1: silent 30 min, then file groups logged, then silent 60 min; review.md is written once at the end."""
        head = self.git('rev-parse', 'HEAD').decode().strip()
        self.d = self.task(rows=(('orchestrator', 'in_progress'), ('code-reviewer', 'in_progress')),
                           journal=[{'ts': ts(BASE), 'kind': 'spawn', 'role': 'code-reviewer', 'head': head}],
                           log=['- %s code-reviewer: started review round 1' % ts(BASE)])
        self.set_worktree(self.wt)
        stamp = lambda: self.stamp_of('code-reviewer')
        self.assertIn('CHECKIN role=code-reviewer ', self.checkin())
        self.assertEqual(stamp()['none_streak'], 1)                     # only its start line so far
        self.log('code-reviewer', 'reviewed file group 1')
        self.log('code-reviewer', 'reviewed file group 2')
        self.assertIn('progress=log none_streak=0 ', self.checkin())
        self.assertIn('progress=none none_streak=1 ', self.checkin())   # silent since: streak 1, not 2

    def test_the_first_check_in_counts_log_lines_after_the_start_line(self):
        head = self.git('rev-parse', 'HEAD').decode().strip()
        self.d = self.task(journal=[{'ts': ts(BASE), 'kind': 'spawn', 'role': 'implementer', 'head': head}],
                           log=['- %s implementer: started step 1' % ts(BASE),
                                '- %s implementer: step 1: tests written' % ts(BASE + 300)])
        self.set_worktree(self.wt)
        self.assertIn('progress=log none_streak=0 ', self.checkin())

    def test_orchestrator_files_are_not_progress(self):
        self.baseline()
        for name in ('log.md', 'journal.jsonl', 'questions.md', 'briefs/implement-s1.md'):
            self.write(name, 'x\n')
        self.assertIn('progress=none none_streak=1 ', self.checkin())

    def test_neither_twice_is_none_with_a_growing_streak(self):
        self.checkin()
        self.assertIn('progress=none none_streak=1 ', self.checkin())
        self.assertIn('progress=none none_streak=2 ', self.checkin())

    def test_a_missing_or_removed_worktree_is_unknown(self):
        for value in (os.path.join(self.tmp, 'gone'), 'removed after merge', 'none'):
            shutil.rmtree(self.state, True)
            self.set_worktree_line(value)
            self.assertIn('progress=unknown none_streak=0 ', self.checkin(), value)

    def set_worktree_line(self, value):
        import re
        p = os.path.join(self.d, 'status.md')
        with open(p, encoding="utf-8") as fh:
            text = fh.read()
        with open(p, 'w', encoding="utf-8", newline="\n") as fh:
            fh.write(re.sub(r'- worktree: .*', lambda m: '- worktree: %s' % value, text))

    def test_a_sparse_suffix_on_the_worktree_value_is_ignored(self):
        self.set_worktree_line('%s (sparse: plugin)' % self.wt)
        self.checkin()
        self.commit('two')
        self.assertIn('progress=commits', self.checkin())

    def test_a_stamp_from_an_older_orch_reads_without_error_and_says_unknown_once(self):
        os.makedirs(self.state, exist_ok=True)
        spawn_id = '%s#0' % ts(BASE)
        with open(os.path.join(self.state, 'checkin-%s.json' % KEY), 'w', encoding="utf-8", newline="\n") as fh:
            json.dump({'implementer': {'spawn': spawn_id, 'n': 1, 'last': BASE + 1800, 'final': False}}, fh)
        self.clock = Clock(BASE + 1800)
        self.assertIn('progress=unknown none_streak=0 ', self.checkin())
        self.assertIn('progress=none none_streak=1 ', self.checkin())

    def test_a_new_spawn_resets_the_baseline_and_the_streak(self):
        self.checkin()
        self.checkin()
        self.assertEqual(self.stamp()['none_streak'], 1)
        t = self.clock.t
        self.d = self.task(journal=[{'ts': ts(BASE), 'kind': 'spawn', 'role': 'implementer'},
                                    {'ts': ts(t), 'kind': 'return', 'role': 'implementer'},
                                    {'ts': ts(t + 60), 'kind': 'spawn', 'role': 'implementer'}], row_ts=ts(t + 60))
        self.set_worktree(self.wt)
        self.assertIn('progress=unknown none_streak=0 ', self.checkin())

    def spawn_with_head(self, head):
        self.d = self.task(journal=[{'ts': ts(BASE), 'kind': 'spawn', 'role': 'implementer', 'head': head}])
        self.set_worktree(self.wt)

    def test_the_first_check_in_uses_the_head_the_spawn_recorded(self):
        head = self.git('rev-parse', 'HEAD').decode().strip()
        self.spawn_with_head(head)
        self.assertIn('progress=none none_streak=1 ', self.checkin())
        self.assertEqual(self.stamp()['head'], head)
        self.assertIn('progress=none none_streak=2 ', self.checkin())

    def test_the_first_check_in_sees_a_commit_made_since_the_spawn(self):
        head = self.git('rev-parse', 'HEAD').decode().strip()
        self.spawn_with_head(head)
        self.commit('two')
        self.assertIn('progress=commits none_streak=0 ', self.checkin())

    def test_the_first_check_in_sees_notes_written_since_the_spawn(self):
        self.spawn_with_head(self.git('rev-parse', 'HEAD').decode().strip())
        self.notes('x\n')
        os.utime(os.path.join(self.d, 'notes.md'), (BASE + 600, BASE + 600))
        self.assertIn('progress=files none_streak=0 ', self.checkin())

    def test_the_first_check_in_sees_a_review_file_written_since_the_spawn(self):
        self.spawn_with_head(self.git('rev-parse', 'HEAD').decode().strip())
        self.write('review.md', 'x\n')
        os.utime(os.path.join(self.d, 'review.md'), (BASE + 600, BASE + 600))
        self.assertIn('progress=files none_streak=0 ', self.checkin())

    def test_a_stamp_with_a_head_but_no_signature_reads_as_unknown(self):
        head = self.git('rev-parse', 'HEAD').decode().strip()
        for older in ({'notes_size': 6}, {'sig': 'f' * 40}):          # step-3 stamp; a stamp with the worktree sig
            with self.subTest(older):
                os.makedirs(self.state, exist_ok=True)
                rec = {'spawn': '%s#0' % ts(BASE), 'n': 1, 'last': BASE + 1800, 'final': False, 'head': head,
                       'none_streak': 1}
                rec.update(older)
                with open(os.path.join(self.state, 'checkin-%s.json' % KEY), 'w', encoding="utf-8", newline="\n") as fh:
                    json.dump({'implementer': rec}, fh)
                self.clock = Clock(BASE + 1800)
                self.assertIn('progress=unknown none_streak=1 ', self.checkin())
                self.assertIn('progress=none none_streak=2 ', self.checkin())
                shutil.rmtree(self.state, True)

    def test_a_spawn_without_a_head_keeps_the_first_check_in_unknown(self):
        self.assertIn('progress=unknown none_streak=0 ', self.checkin())

    def test_a_final_line_carries_no_progress_field(self):
        d = self.task(rows=(('orchestrator', 'in_progress'), ('implementer', 'done')),
                      journal=[{'ts': ts(BASE), 'kind': 'spawn', 'role': 'implementer'}])
        code, line = self.run_wait(lambda: est(), task_dir=d, interval=30, max_sec=3600)
        self.assertEqual(code, 11)
        self.assertIn('final=done', line)
        self.assertNotIn('progress=', line)
        self.assertNotIn('none_streak', line)


class TestHarnessCheckin(Base):
    """The harness's own record of a spawn: the driver transcript's task notice (`finished` / `waiting`) and the
    subagent's files wake the wait (`final=finished`, `progress=hung`). Fixtures are real-shaped transcript, meta and
    notice lines in a scratch HOME; every miss falls back to the existing behaviour."""

    TID = 'toolu_01AbCdEfGhIjKlMnOpQrStUv'

    def setUp(self):
        Base.setUp(self)
        self.home = os.path.join(self.tmp, 'home')
        self.sdir = os.path.join(self.home, 'projects', '-proj-a', SID, 'subagents')
        os.makedirs(self.sdir)
        self.driver = os.path.join(self.home, 'projects', '-proj-a', SID + '.jsonl')
        self.write_driver([])
        self.d = self.task(journal=[{'ts': ts(BASE), 'kind': 'spawn', 'role': 'implementer'}])

    @staticmethod
    def iso(t):
        return time.strftime('%Y-%m-%dT%H:%M:%S.000Z', time.gmtime(t))

    def notice(self, tid, t, how='finished', desc='orch-implementer-sonnet[high]: step "1" ] done'):
        tail = {'finished': 'finished', 'waiting': 'is waiting on its own background work',
                'failed': 'failed'}[how]
        content = ('<task-notification>\n<task-id>a1b2c3</task-id>\n<tool-use-id>%s</tool-use-id>\n'
                   '<output-file>/tmp/x/tasks/a1b2c3.output</output-file>\n<status>completed</status>\n'
                   '<summary>Agent "%s" %s</summary>\n<result>r</result>\n</task-notification>' % (tid, desc, tail))
        return json.dumps({'type': 'queue-operation', 'operation': 'enqueue', 'timestamp': self.iso(t),
                           'sessionId': SID, 'content': content})

    def write_driver(self, lines, tail=''):
        with open(self.driver, 'w', encoding="utf-8", newline="\n") as fh:
            fh.write(json.dumps({'type': 'user', 'timestamp': self.iso(BASE - 10), 'sessionId': SID}) + '\n')
            for line in lines:
                fh.write(line + '\n')
            fh.write(tail)

    def agent(self, name='a1', agent_type='orch:implementer', tid=None, t0=BASE + 60, mtime=BASE + 60):
        base = os.path.join(self.sdir, 'agent-%s' % name)
        with open(base + '.meta.json', 'w', encoding="utf-8", newline="\n") as fh:
            json.dump({'agentType': agent_type, 'description': 'd', 'toolUseId': tid or self.TID, 'spawnDepth': 1}, fh)
        with open(base + '.jsonl', 'w', encoding="utf-8", newline="\n") as fh:
            fh.write(json.dumps({'type': 'user', 'isSidechain': True, 'agentId': name, 'timestamp': self.iso(t0),
                                 'sessionId': SID, 'message': {'role': 'user', 'content': 'go'}}) + '\n')
        os.utime(base + '.jsonl', (mtime, mtime))
        return base + '.jsonl'

    def go(self, now, max_sec=30):
        self.clock = Clock(now)
        shutil.rmtree(self.state, True)
        return self.run_wait(lambda: est(), task_dir=self.d, sid=SID, home=self.home, interval=30, max_sec=max_sec)

    def test_a_finished_notice_3_minutes_old_with_no_return_wakes_with_final_finished(self):
        self.agent()
        self.write_driver([self.notice(self.TID, BASE + 600)])
        code, line = self.go(BASE + 780)
        self.assertEqual(code, 11, line)
        self.assertIn('CHECKIN role=implementer silent_min=3 interval=2 final=finished ', line)
        self.assertNotIn('progress=', line)

    def test_final_finished_fires_once_per_spawn_and_is_not_a_ladder_check_in(self):
        self.agent()
        self.write_driver([self.notice(self.TID, BASE + 600)])
        self.assertEqual(self.go(BASE + 780)[0], 11)
        self.clock = Clock(BASE + 840)
        code, _ = self.run_wait(lambda: est(), task_dir=self.d, sid=SID, home=self.home, interval=30, max_sec=30)
        self.assertEqual(code, 13)
        with open(os.path.join(self.state, 'checkin-%s.json' % KEY), encoding="utf-8") as fh:
            self.assertEqual(json.load(fh)['implementer']['n'], 0)

    def test_a_finished_notice_1_minute_old_wakes_nothing(self):
        self.agent()
        self.write_driver([self.notice(self.TID, BASE + 600)])
        self.assertEqual(self.go(BASE + 660)[0], 13)

    def test_the_notice_is_found_when_it_arrives_while_waiting(self):
        self.agent()
        self.clock = Clock(BASE + 600)
        self.clock.hooks.append((BASE + 630, lambda: self.write_driver([self.notice(self.TID, BASE + 640, 'failed')])))
        code, line = self.run_wait(lambda: est(), task_dir=self.d, sid=SID, home=self.home, interval=30,
                                   max_sec=3600)
        self.assertEqual((code, self.clock.t), (11, BASE + 780), line)
        self.assertIn('final=finished', line)

    def test_a_waiting_notice_with_a_stale_transcript_is_not_hung_and_not_finished(self):
        self.agent(mtime=BASE)
        self.write_driver([self.notice(self.TID, BASE + 600, 'waiting')])
        self.assertEqual(self.go(BASE + 1500)[0], 13)

    def test_a_later_finished_notice_beats_an_earlier_waiting_one(self):
        self.agent()
        self.write_driver([self.notice(self.TID, BASE + 300, 'waiting'), self.notice(self.TID, BASE + 600)])
        self.assertIn('final=finished', self.go(BASE + 780)[1])

    def test_no_notice_and_a_transcript_25_minutes_stale_is_progress_hung(self):
        self.agent(mtime=BASE)
        code, line = self.go(BASE + 1500)
        self.assertEqual(code, 11, line)
        self.assertIn('CHECKIN role=implementer silent_min=25 interval=20 progress=hung none_streak=0 ', line)

    def test_no_notice_and_a_transcript_15_minutes_stale_is_quiet(self):
        self.agent(mtime=BASE + 600)
        self.assertEqual(self.go(BASE + 1500)[0], 13)

    def test_hung_fires_once_and_counts_as_a_ladder_check_in(self):
        self.agent(mtime=BASE)
        self.assertEqual(self.go(BASE + 1500)[0], 11)
        self.clock = Clock(BASE + 1560)
        code, _ = self.run_wait(lambda: est(), task_dir=self.d, sid=SID, home=self.home, interval=30, max_sec=30)
        self.assertEqual(code, 13)
        with open(os.path.join(self.state, 'checkin-%s.json' % KEY), encoding="utf-8") as fh:
            st = json.load(fh)['implementer']
        self.assertEqual((st['n'], st['hung']), (1, True))

    def test_a_spawn_matching_two_candidates_equally_gives_no_signal(self):
        self.agent('a1')
        self.agent('a2', tid='toolu_01ZzZzZzZzZzZzZzZzZzZzZz')
        self.write_driver([self.notice(self.TID, BASE + 600)])
        self.assertEqual(self.go(BASE + 780)[0], 13)

    def test_the_nearest_candidate_wins_and_another_role_is_ignored(self):
        self.agent('a1', t0=BASE + 3000)            # outside the window
        self.agent('a2', agent_type='orch:planner', tid='toolu_01Planner')
        self.agent('a3', tid='toolu_01Mine', t0=BASE + 90)
        self.write_driver([self.notice('toolu_01Planner', BASE + 600), self.notice(self.TID, BASE + 600),
                           self.notice('toolu_01Mine', BASE + 600)])
        self.assertIn('final=finished', self.go(BASE + 780)[1])

    def test_a_notice_older_than_the_spawn_is_ignored(self):
        self.agent()
        self.write_driver([self.notice(self.TID, BASE - 3600)])
        self.assertEqual(self.go(BASE + 780)[0], 13)

    def test_a_truncated_or_garbled_transcript_does_not_raise(self):
        self.agent()
        self.write_driver(['{"type":"queue-operation","operation":"enqueue","content":"<tool-use-id>x</tool-use-id>',
                           'not json at all'], tail='{"type":"queue-oper')
        self.assertEqual(self.go(BASE + 780)[0], 13)
        os.unlink(self.driver)
        self.assertEqual(self.go(BASE + 780)[0], 13)

    def test_the_session_comes_from_status_md_when_the_wait_has_none(self):
        self.agent()
        self.write_driver([self.notice(self.TID, BASE + 600)])
        p = os.path.join(self.d, 'status.md')
        with open(p, encoding="utf-8") as fh:
            text = fh.read()
        with open(p, 'w', encoding="utf-8", newline="\n") as fh:
            fh.write(text.replace('- mode: standard', '- mode: standard\n- driver_session: %s' % SID))
        self.clock = Clock(BASE + 780)
        code, line = self.run_wait(lambda: est(), task_dir=self.d, home=self.home, interval=30, max_sec=30)
        self.assertEqual(code, 11, line)
        self.assertIn('final=finished', line)

    def test_a_row_that_is_final_keeps_its_own_report(self):
        self.agent()
        self.write_driver([self.notice(self.TID, BASE + 600)])
        self.d = self.task(rows=(('orchestrator', 'in_progress'), ('implementer', 'done')), row_ts=ts(BASE + 600),
                           journal=[{'ts': ts(BASE), 'kind': 'spawn', 'role': 'implementer'}])
        self.assertIn('final=done', self.go(BASE + 1000, max_sec=600)[1])

    def append_agent(self, path, rec):
        with open(path, 'a', encoding="utf-8", newline="\n") as fh:
            fh.write(json.dumps(rec) + '\n')

    def test_a_pending_tool_call_with_a_stale_transcript_is_busy_not_hung(self):
        path = self.agent(mtime=BASE)
        self.append_agent(path, {'type': 'assistant', 'timestamp': self.iso(BASE + 70),
                                 'message': {'role': 'assistant', 'stop_reason': 'tool_use',
                                             'content': [{'type': 'text', 'text': 'run it'},
                                                         {'type': 'tool_use', 'id': 'toolu_x', 'name': 'Bash', 'input': {}}]}})
        self.append_agent(path, {'type': 'api-request', 'timestamp': self.iso(BASE + 71)})
        os.utime(path, (BASE, BASE))
        self.assertEqual(self.go(BASE + 1500)[0], 13)
        self.assertEqual(usage.harness_state(self.home, SID, 'implementer', BASE + 59, {}), ('busy', BASE))
        # the tool's result came back and then nothing for 25 minutes: hung
        self.append_agent(path, {'type': 'user', 'timestamp': self.iso(BASE + 80),
                                 'message': {'role': 'user', 'content': [{'type': 'tool_result', 'tool_use_id': 'toolu_x'}]}})
        os.utime(path, (BASE, BASE))
        code, line = self.go(BASE + 1500)
        self.assertEqual(code, 11, line)
        self.assertIn('progress=hung', line)

    def test_an_unreadable_last_record_gives_no_signal(self):
        path = self.agent(mtime=BASE)
        with open(path, 'w', encoding="utf-8", newline="\n") as fh:
            fh.write('{"type":"api-request"}\n')
        os.utime(path, (BASE, BASE))
        self.assertEqual(self.go(BASE + 1500)[0], 13)

    def test_parallel_spawns_of_one_role_type_get_no_signal(self):
        self.agent('a1', t0=BASE + 65)
        self.agent('a2', tid='toolu_01Second', t0=BASE + 80)
        self.write_driver([self.notice(self.TID, BASE + 600)])
        self.d = self.task(rows=(('orchestrator', 'in_progress'), ('implementer:a', 'in_progress'),
                                 ('implementer:b', 'in_progress')),
                           journal=[{'ts': ts(BASE), 'kind': 'spawn', 'role': 'implementer:a'},
                                    {'ts': ts(BASE), 'kind': 'spawn', 'role': 'implementer:b'}])
        peers = [BASE + 59]
        for role in ('implementer:a', 'implementer:b'):
            self.assertEqual(usage.harness_state(self.home, SID, role, BASE + 59, {}, peers), (None, None), role)
        self.assertEqual(self.go(BASE + 780)[0], 13)
        os.utime(os.path.join(self.sdir, 'agent-a1.jsonl'), (BASE, BASE))
        self.assertEqual(self.go(BASE + 1500)[0], 13)   # nor hung
        # one open spawn of the base: the signal is back
        self.d = self.task(journal=[{'ts': ts(BASE), 'kind': 'spawn', 'role': 'implementer'}])
        self.assertEqual(usage.harness_state(self.home, SID, 'implementer', BASE + 59, {}, []), ('finished', BASE + 600))

    def test_the_transcript_is_read_from_the_last_offset(self):
        self.write_driver([self.notice(self.TID, BASE + 600, 'waiting')])
        tail = usage.TranscriptTail(self.driver)
        tail.update()
        first = tail.off
        self.assertEqual(tail.latest[self.TID][1], 'waiting')
        with open(self.driver, 'a', encoding="utf-8", newline="\n") as fh:
            fh.write(self.notice(self.TID, BASE + 700) + '\n' + '{"half')
        tail.update()
        self.assertEqual((tail.latest[self.TID], tail.off > first), ((BASE + 700, 'finished'), True))
        off = tail.off
        tail.update()
        self.assertEqual(tail.off, off)
        with open(self.driver, 'w', encoding="utf-8", newline="\n") as fh:    # rewritten shorter: starts over
            fh.write('{}\n')
        tail.update()
        self.assertEqual((tail.latest, tail.off), ({}, 3))

    def test_harness_state_values(self):
        self.agent(mtime=BASE + 100)
        cache = {}
        t = BASE + 59
        self.assertEqual(usage.harness_state(self.home, SID, 'implementer', t, cache), ('running', BASE + 100))
        with open(self.driver, 'a', encoding="utf-8", newline="\n") as fh:
            fh.write(self.notice(self.TID, BASE + 500) + '\n')
        self.assertEqual(usage.harness_state(self.home, SID, 'implementer', t, cache), ('finished', BASE + 500))
        self.assertEqual(usage.harness_state(self.home, SID, 'planner', t, cache), (None, None))
        self.assertEqual(usage.harness_state(self.home, '../x', 'implementer', t, cache), (None, None))
        self.assertEqual(usage.harness_state(self.home, None, 'implementer', t, cache), (None, None))


class TestParkedRole(Base):
    """A role the harness reports `waiting` on its own job: the end of that job wakes the wait with
    final=job-ended unless the role wakes by itself, and a final row is held until then. Notices are real-shaped: the
    subagent's id as <task-id> (the tool-use id is optional), and the end of the role's own Monitor carries that tool
    call's id."""

    AID = 'a1e4c52b3c64b081d'
    TID = 'toolu_01SpawnCallOfTheAgentXyz'
    T = BASE + 600                      # the `waiting` notice

    iso = staticmethod(TestHarnessCheckin.iso)
    write_driver = TestHarnessCheckin.write_driver

    def setUp(self):
        Base.setUp(self)
        self.home = os.path.join(self.tmp, 'home')
        self.sdir = os.path.join(self.home, 'projects', '-proj-a', SID, 'subagents')
        os.makedirs(self.sdir)
        self.driver = os.path.join(self.home, 'projects', '-proj-a', SID + '.jsonl')
        self.write_driver([self.agent_notice(self.T)])
        self.agent(tools=('toolu_M',))
        self.park()

    def record(self, t, content):
        return json.dumps({'type': 'queue-operation', 'operation': 'enqueue', 'timestamp': self.iso(t),
                           'sessionId': SID, 'content': content})

    def agent_notice(self, t, how='waiting', tid=None, task=None, result='r'):
        tail = {'finished': 'finished', 'waiting': 'is waiting on its own background work'}[how]
        task = task or self.AID
        return self.record(t, '<task-notification>\n<task-id>%s</task-id>\n%s<output-file>/tmp/x/%s.output</output-file>\n'
                              '<status>completed</status>\n<summary>Agent "step" %s</summary>\n<note>n</note>\n'
                              '<result>%s</result>\n</task-notification>'
                           % (task, '<tool-use-id>%s</tool-use-id>\n' % tid if tid else '', task, tail, result))

    def end_notice(self, tool, t, summary='Monitor "job" stream ended'):
        return self.record(t, '<task-notification>\n<task-id>bmon1</task-id>\n<tool-use-id>%s</tool-use-id>\n'
                              '<output-file>/tmp/x/bmon1.output</output-file>\n<status>completed</status>\n'
                              '<summary>%s</summary>\n<event>done</event>\n</task-notification>' % (tool, summary))

    def add_driver(self, *lines):
        with open(self.driver, 'a', encoding="utf-8", newline="\n") as fh:
            fh.write(''.join(line + '\n' for line in lines))

    def agent(self, tools=(), mtime=None, t0=BASE - 3600, agent_type='orch:implementer', name=None):
        """A reused subagent: its first record is an hour before the spawn."""
        base = os.path.join(self.sdir, 'agent-%s' % (name or self.AID))
        with open(base + '.meta.json', 'w', encoding="utf-8", newline="\n") as fh:
            json.dump({'agentType': agent_type, 'description': 'd', 'toolUseId': self.TID, 'spawnDepth': 1}, fh)
        with open(base + '.jsonl', 'w', encoding="utf-8", newline="\n") as fh:
            fh.write(json.dumps({'type': 'user', 'agentId': self.AID, 'timestamp': self.iso(t0),
                                 'message': {'role': 'user', 'content': 'go'}}) + '\n')
        self.tool_calls(base + '.jsonl', tools, self.T if mtime is None else mtime)
        return base + '.jsonl'

    def tool_calls(self, path, tools, mtime):
        with open(path, 'a', encoding="utf-8", newline="\n") as fh:
            for tool in tools:
                fh.write(json.dumps({'type': 'assistant', 'timestamp': self.iso(self.T - 60), 'message': {
                    'role': 'assistant', 'content': [{'type': 'tool_use', 'id': tool, 'name': 'Monitor', 'input': {}}]}}) + '\n')
                fh.write(json.dumps({'type': 'user', 'timestamp': self.iso(self.T - 59), 'message': {
                    'role': 'user', 'content': [{'type': 'tool_result', 'tool_use_id': tool}]}}) + '\n')
        os.utime(path, (mtime, mtime))

    def agent_path(self):
        return os.path.join(self.sdir, 'agent-%s.jsonl' % self.AID)

    def park(self, row='blocked', row_ts=None, extra=None):
        spawn = {'ts': ts(BASE), 'kind': 'spawn', 'role': 'implementer', 'reused': True, 'agent_id': self.AID}
        spawn.update(extra or {})
        self.d = self.task(rows=(('orchestrator', 'in_progress'), ('implementer', row)),
                           row_ts=row_ts or ts(self.T - 60), journal=[spawn])

    def wait_from(self, now, max_sec=30, hooks=()):
        """One wait started at `now`, keeping the check-in stamps of earlier ones."""
        self.clock = Clock(now)
        self.clock.hooks.extend(hooks)
        return self.run_wait(lambda: est(), task_dir=self.d, sid=SID, home=self.home, interval=30, max_sec=max_sec)

    def state_of(self, spawn_ts=BASE + 59, peers=(), agent_id=AID):
        return usage.harness_state(self.home, SID, 'implementer', spawn_ts, {}, peers, agent_id)

    def stamp(self):
        with open(os.path.join(self.state, 'checkin-%s.json' % KEY), encoding="utf-8") as fh:
            return json.load(fh)['implementer']

    def end_hook(self, at, tool='toolu_M'):
        return (at, lambda: self.add_driver(self.end_notice(tool, at)))

    # -- the incident
    def test_an_own_job_end_the_role_slept_through_is_job_ended_with_its_agent_id(self):
        code, line = self.wait_from(self.T, max_sec=3600, hooks=[self.end_hook(self.T + 440)])
        self.assertEqual(code, 11, line)
        self.assertEqual(self.clock.t - self.T, 570)        # the first 30 s tick at/after the end + 2 min
        self.assertIn('CHECKIN role=implementer silent_min=2 interval=2 final=job-ended agent=%s ' % self.AID, line)
        self.assertNotIn('progress=', line)
        self.assertEqual((self.stamp()['job_ended'], self.stamp()['final'], self.stamp()['finished'], self.stamp()['n']),
                         (self.T, False, False, 0))

    def test_before_the_job_ends_a_final_row_is_held(self):
        self.assertEqual(self.wait_from(self.T + 300)[0], 13)
        self.assertEqual(self.wait_from(self.T, max_sec=420)[0], 13)

    def test_a_role_that_woke_after_the_end_is_not_job_ended(self):
        self.add_driver(self.end_notice('toolu_M', self.T + 440))
        os.utime(self.agent_path(), (self.T + 470, self.T + 470))
        self.assertIn(self.state_of()[0], ('running', 'busy'))
        self.assertNotIn('job-ended', self.wait_from(self.T + 600)[1])

    def test_a_write_within_the_slack_of_the_end_is_still_job_ended(self):
        self.add_driver(self.end_notice('toolu_M', self.T + 440))
        os.utime(self.agent_path(), (self.T + 444, self.T + 444))
        self.assertEqual(self.state_of(), ('job-ended', self.T + 440))

    def test_the_end_of_a_task_the_role_does_not_own_wakes_nothing(self):
        self.add_driver(self.end_notice('toolu_OTHER', self.T + 440))
        self.assertEqual(self.state_of(), ('waiting', self.T))
        self.assertEqual(self.wait_from(self.T + 600)[0], 13)

    def test_an_agent_summary_is_never_an_own_end_even_for_an_own_tool_id(self):
        self.add_driver(self.end_notice('toolu_M', self.T + 440, 'Agent "child" finished'))
        self.assertEqual(self.state_of(), ('waiting', self.T))

    def test_an_end_before_the_newest_waiting_notice_wakes_nothing(self):
        self.write_driver([self.end_notice('toolu_M', self.T - 100), self.agent_notice(self.T)])
        self.assertEqual(self.state_of(), ('waiting', self.T))
        self.assertEqual(self.wait_from(self.T + 600)[0], 13)

    def test_job_ended_fires_once_per_waiting_notice_and_a_second_park_fires_again(self):
        self.add_driver(self.end_notice('toolu_M', self.T + 440))
        code, line = self.wait_from(self.T + 570)
        self.assertEqual(code, 11, line)
        self.assertEqual(self.wait_from(self.T + 600, max_sec=240)[0], 13)     # re-armed: not repeated
        t2 = self.T + 900                                                       # it woke, parked again
        self.tool_calls(self.agent_path(), ('toolu_M2',), t2)
        self.add_driver(self.agent_notice(t2, tid='toolu_01SendMessage'), self.end_notice('toolu_M2', t2 + 100))
        code, line = self.wait_from(t2 + 230)
        self.assertEqual(code, 11, line)
        self.assertIn('final=job-ended agent=%s ' % self.AID, line)
        self.assertEqual(self.stamp()['job_ended'], t2)

    def test_an_unresumed_role_still_gets_its_final_row_report_later(self):
        self.add_driver(self.end_notice('toolu_M', self.T + 440))
        self.assertIn('final=job-ended', self.wait_from(self.T + 570)[1])
        code, line = self.wait_from(self.T + 600, max_sec=3600)
        self.assertEqual((code, self.clock.t - self.T), (11, 570 + 300), line)
        self.assertIn('final=blocked', line)

    def test_a_row_final_report_does_not_suppress_a_later_job_ended(self):
        self.write_driver([])
        self.assertIn('final=blocked', self.wait_from(self.T + 600)[1])
        t2 = self.T + 700
        self.add_driver(self.agent_notice(t2), self.end_notice('toolu_M', t2 + 100))
        os.utime(self.agent_path(), (t2, t2))
        self.assertIn('final=job-ended', self.wait_from(t2 + 230)[1])

    def test_a_row_waiting_gets_no_check_in(self):
        self.park(row='waiting')
        self.add_driver(self.end_notice('toolu_M', self.T + 440))
        self.assertEqual(self.wait_from(self.T + 600, max_sec=3600)[0], 13)

    def test_a_returned_spawn_gets_no_check_in(self):
        self.add_driver(self.end_notice('toolu_M', self.T + 440))
        with open(os.path.join(self.d, 'journal.jsonl'), 'a', encoding="utf-8", newline="\n") as fh:
            fh.write(json.dumps({'ts': ts(self.T), 'kind': 'return', 'role': 'implementer'}) + '\n')
        self.assertEqual(self.wait_from(self.T + 600, max_sec=3600)[0], 13)

    def test_an_in_progress_waiting_role_is_progress_waiting_and_keeps_the_streak(self):
        wt = os.path.join(self.tmp, 'wt')
        os.makedirs(wt)
        env = dict(os.environ, GIT_AUTHOR_NAME='t', GIT_AUTHOR_EMAIL='t@t', GIT_COMMITTER_NAME='t',
                   GIT_COMMITTER_EMAIL='t@t')
        for args in (('init', '-q'), ('commit', '-q', '--allow-empty', '-m', 'one')):
            subprocess.run(('git', '-c', 'core.hooksPath=/dev/null', '-C', wt) + args, env=env, check=True)
        self.park(row='in_progress', row_ts=ts(BASE))
        TestCheckinProgress.set_worktree(self, wt)
        self.write_driver([])
        os.unlink(self.agent_path())                          # no signal yet: two ordinary check-ins
        self.assertIn('progress=unknown none_streak=0 ', self.wait_from(BASE, max_sec=6 * 3600)[1])
        self.assertIn('progress=none none_streak=1 ', self.wait_from(self.clock.t, max_sec=6 * 3600)[1])
        now = self.clock.t
        self.agent(tools=('toolu_M',), mtime=now)
        self.write_driver([self.agent_notice(now)])
        code, line = self.wait_from(now, max_sec=6 * 3600)
        self.assertEqual(code, 11, line)
        self.assertIn('progress=waiting none_streak=1 ', line)
        self.assertEqual(self.stamp()['none_streak'], 1)

    def test_a_final_row_held_past_the_park_limit_is_reported(self):
        code, line = self.wait_from(self.T, max_sec=400 * 60)
        self.assertEqual((code, self.clock.t - self.T), (11, usage.PARK_MAX_MIN * 60), line)
        self.assertIn('final=blocked', line)

    def test_a_final_finished_report_does_not_suppress_the_final_row_report(self):
        self.write_driver([self.agent_notice(self.T, 'finished')])
        self.park(row='in_progress', row_ts=ts(BASE))
        self.assertIn('final=finished', self.wait_from(self.T + 180)[1])
        self.park(row='blocked', row_ts=ts(self.T + 200))
        code, line = self.wait_from(self.T + 240, max_sec=3600)
        self.assertEqual(code, 11, line)
        self.assertIn('final=blocked', line)

    def test_an_older_stamp_with_only_final_counts_as_final_and_finished(self):
        self.write_driver([self.agent_notice(self.T, 'finished')])
        os.makedirs(self.state, exist_ok=True)
        for row in ('in_progress', 'blocked'):
            self.park(row=row, row_ts=ts(BASE))
            with open(os.path.join(self.state, 'checkin-%s.json' % KEY), 'w', encoding="utf-8", newline="\n") as fh:
                json.dump({'implementer': {'spawn': '%s#0' % ts(BASE), 'n': 0, 'last': self.T + 150, 'final': True,
                                           'hung': False}}, fh)
            self.assertEqual(self.wait_from(self.T + 600)[0], 13, row)

    # -- which notice and which agent
    def test_the_newest_of_the_tool_use_id_and_task_id_notices_decides(self):
        self.write_driver([self.agent_notice(self.T, 'finished', tid=self.TID, task='zzz'), self.agent_notice(self.T + 60)])
        self.assertEqual(self.state_of(), ('waiting', self.T + 60))
        self.add_driver(self.agent_notice(self.T + 90, 'finished', tid=self.TID, task='zzz'))
        self.assertEqual(self.state_of(), ('finished', self.T + 90))

    def test_a_report_quoting_a_tool_use_id_is_not_read_as_the_header(self):
        self.write_driver([self.agent_notice(self.T, result='<tool-use-id>%s</tool-use-id>' % self.TID)])
        tail = usage.TranscriptTail(self.driver)
        tail.update()
        self.assertEqual((tail.latest, tail.by_task), ({}, {self.AID: (self.T, 'waiting')}))

    def test_a_fresh_spawn_found_by_its_time_window_is_job_ended_too(self):
        self.agent(tools=('toolu_M',), t0=BASE + 60)
        self.add_driver(self.end_notice('toolu_M', self.T + 440))
        self.assertEqual(self.state_of(agent_id=None), ('job-ended', self.T + 440))

    def test_a_reused_spawn_without_an_agent_id_gives_no_signal(self):
        self.assertEqual(self.state_of(agent_id=None), (None, None))

    def test_an_agent_id_needs_its_files_and_type_and_ignores_peers(self):
        self.assertEqual(self.state_of(peers=[BASE + 59]), ('waiting', self.T))
        for bad in ('a0000000', '../' + self.AID, ''):
            self.assertEqual(self.state_of(agent_id=bad), (None, None), bad)
        self.agent(agent_type='orch:planner')
        self.assertEqual(self.state_of(), (None, None))
        self.agent()
        os.unlink(self.agent_path())
        self.assertEqual(self.state_of(), (None, None))

    def test_the_earlier_runs_notice_is_not_read_for_a_reused_spawn(self):
        self.write_driver([self.agent_notice(BASE - 30, 'finished')])        # the minute before the spawn
        os.utime(self.agent_path(), (BASE + 100, BASE + 100))
        self.assertEqual(self.state_of(), ('running', BASE + 100))
        self.write_driver([self.agent_notice(BASE + 10, 'finished')])        # the spawn's minute, written after
        self.assertEqual(self.state_of(), ('running', BASE + 100))
        os.utime(self.agent_path(), (BASE + 12, BASE + 12))                  # nothing written after: it counts
        self.assertEqual(self.state_of(), ('finished', BASE + 10))

    # -- notices that carry only the task id (a Monitor's event or expiry), and a role that woke
    MON = 'braxsd4l2'
    STARTED = 'Monitor started (task braxsd4l2, expires in 30m unless the source ends first)'

    def event_notice(self, task, t, event='[Monitor expired after 30m with no events delivered. Re-arm it if needed.]'):
        return self.record(t, '<task-notification>\n<task-id>%s</task-id>\n<summary>Monitor event: "chain run"</summary>\n'
                              '<event>%s</event>\n</task-notification>' % (task, event))

    def append_records(self, path, records, mtime=None):
        with open(path, 'a', encoding="utf-8", newline="\n") as fh:
            fh.write(''.join(json.dumps(r) + '\n' for r in records))
        mtime = self.T if mtime is None else mtime
        os.utime(path, (mtime, mtime))

    def said(self, kind, content):
        return {'type': kind, 'timestamp': self.iso(self.T - 30), 'message': {'role': kind, 'content': content}}

    def tool_result(self, content, path=None, mtime=None):
        self.append_records(path or self.agent_path(), [self.said('user', [
            {'type': 'tool_result', 'tool_use_id': 'toolu_S', 'content': content}])], mtime)

    def pending_call(self, mtime):
        self.append_records(self.agent_path(), [self.said('assistant', [
            {'type': 'tool_use', 'id': 'toolu_P', 'name': 'Bash', 'input': {}}])], mtime)

    def test_a_monitor_that_expired_under_a_parked_role_is_job_ended(self):
        self.tool_result(self.STARTED)
        end = self.T + 1800
        code, line = self.wait_from(self.T, max_sec=3600,
                                    hooks=[(end, lambda: self.add_driver(self.event_notice(self.MON, end)))])
        self.assertEqual(code, 11, line)
        self.assertEqual(self.clock.t - self.T, 1920)
        self.assertIn('silent_min=2 interval=2 final=job-ended agent=%s ' % self.AID, line)

    def test_a_monitor_event_for_an_own_task_after_the_park_is_job_ended(self):
        self.tool_result([{'type': 'text', 'text': self.STARTED}])
        self.add_driver(self.event_notice(self.MON, self.T + 440, 'step 3 of 9 done'))
        self.assertEqual(self.state_of(), ('job-ended', self.T + 440))
        self.assertIn('final=job-ended', self.wait_from(self.T + 600)[1])

    def test_an_event_before_the_park_does_not_hide_a_later_one(self):
        self.tool_result(self.STARTED)
        self.write_driver([self.event_notice(self.MON, self.T - 100), self.agent_notice(self.T),
                           self.event_notice(self.MON, self.T + 440)])
        self.assertEqual(self.state_of(), ('job-ended', self.T + 440))

    def test_a_task_id_in_assistant_text_or_a_prompt_is_not_own(self):
        self.append_records(self.agent_path(), [self.said('assistant', [{'type': 'text', 'text': self.STARTED}]),
                                                self.said('user', self.STARTED),
                                                self.said('user', [{'type': 'text', 'text': self.STARTED}])])
        self.add_driver(self.event_notice(self.MON, self.T + 440))
        self.assertEqual(self.state_of(), ('waiting', self.T))
        self.assertEqual(self.wait_from(self.T + 600)[0], 13)

    def test_a_task_id_in_another_agents_tool_result_is_not_own(self):
        other = self.agent(name='b00000000000000b')
        self.tool_result(self.STARTED, path=other)
        self.add_driver(self.event_notice(self.MON, self.T + 440))
        self.assertEqual(self.state_of(), ('waiting', self.T))

    def test_a_task_id_must_be_a_whole_word(self):
        self.tool_result('see x%sy and %s9' % (self.MON, self.MON))
        self.add_driver(self.event_notice(self.MON, self.T + 440))
        self.assertEqual(self.state_of(), ('waiting', self.T))

    def test_the_tool_result_words_are_read_from_the_last_offset(self):
        cache = {}
        self.assertEqual(usage._own_ids(self.agent_path(), cache)[1], set())
        off = cache['own'][self.agent_path()][0]
        self.tool_result('Command running in background with ID: bwktbhexu.')
        self.assertIn('bwktbhexu', usage._own_ids(self.agent_path(), cache)[1])
        self.assertGreater(cache['own'][self.agent_path()][0], off)

    def test_a_woken_role_in_a_tool_call_is_busy_even_with_a_later_own_event(self):
        self.tool_result(self.STARTED)
        self.pending_call(self.T + 60)
        self.add_driver(self.event_notice(self.MON, self.T + 440))
        self.assertEqual(self.state_of(), ('busy', self.T + 60))

    # -- a final row whose role is awake again: its row is the old one until it checkpoints
    def resume(self, t, record=None):
        """The role takes a message (or any `record`) at `t`."""
        self.append_records(self.agent_path(), [dict(record or {'type': 'user', 'message': {
            'role': 'user', 'content': 'orch: continue your assignment'}}, timestamp=self.iso(t))], t)

    def resumed_after_job_ended(self):
        self.add_driver(self.end_notice('toolu_M', self.T + 440))
        self.assertIn('final=job-ended', self.wait_from(self.T + 570)[1])
        self.resume(self.T + 600)

    def assert_final_row_at(self, start, at):
        code, line = self.wait_from(start, max_sec=8 * 3600)
        self.assertEqual((code, self.clock.t - self.T), (11, at - self.T), line)
        self.assertIn('final=blocked', line)

    def check_ins(self, start, until, hooks=()):
        """Every CHECKIN from `start` to `until`, one re-armed wait after another: [(seconds after T, line)]."""
        out, t, hooks = [], start, list(hooks)
        while t < until:
            code, line = self.wait_from(t, max_sec=until - t, hooks=[h for h in hooks if h[0] > t])
            if code != 11:
                break
            t = self.clock.t
            out.append((t - self.T, line))
        return out

    def assert_ladder_then_final(self, seen, base):
        """`seen` (check_ins) is the ladder's in_progress check-ins counted from `base`, then the final row's report
        FINAL_FIRST_MIN after the last of them, and nothing after it."""
        due, want = base, []
        for minutes in usage.CHECKIN_LADDER:
            due += minutes * 60
            want.append((due - self.T, 'interval=%d progress=' % minutes))
            due = due + 30 if (due - self.T) % 30 else due     # the wait ticks every 30 s from a tick-aligned start
        want.append((due + usage.FINAL_FIRST_MIN * 60 - self.T, 'interval=5 final=blocked'))
        self.assertEqual([t for t, _ in seen], [t for t, _ in want], seen)
        for (_, line), (_, part) in zip(seen, want):
            self.assertIn(part, line)

    def test_a_looping_resumed_role_gets_the_ladder_and_then_its_final_row(self):
        # the F1 resume, then a transcript write every 15 min for 8 h and no checkpoint: checked like an in_progress
        # role (30, 60, 120, 120 min from the job-ended CHECKIN), and its row reported after the ladder
        self.resumed_after_job_ended()
        self.assertEqual(self.state_of(), ('running', self.T + 600))
        writes = [(t, lambda t=t: self.resume(t)) for t in range(self.T + 1500, self.T + 8 * 3600, 900)]
        self.assert_ladder_then_final(self.check_ins(self.T + 600, self.T + 8 * 3600, writes), self.T + 570)
        self.assertFalse(any('final=' in line for _, line in self.check_ins(self.clock.t, self.T + 9 * 3600, writes)))

    def test_a_resumed_role_that_went_silent_without_a_notice_is_reported_after_the_hung_time(self):
        self.resumed_after_job_ended()
        self.assert_final_row_at(self.T + 600, self.T + 600 + usage.HUNG_MIN * 60)

    def test_a_resumed_role_in_a_tool_call_gets_the_ladder_and_then_its_final_row(self):
        self.resumed_after_job_ended()
        self.pending_call(self.T + 630)
        self.assert_ladder_then_final(self.check_ins(self.T + 630, self.T + 8 * 3600), self.T + 570)

    def test_a_resumed_role_that_sets_a_final_row_again_is_reported_as_usual(self):
        self.resumed_after_job_ended()
        self.park(row='blocked', row_ts=ts(self.T + 900))                # newer than the wake, the role still runs
        self.assert_final_row_at(self.T + 900, self.T + 900 + 60 + usage.FINAL_FIRST_MIN * 60)

    def no_notice_final_row(self, busy):
        """No notice at all, the row set in this spawn: reported FINAL_FIRST_MIN after the row, as on main."""
        self.write_driver([])
        if busy:
            self.pending_call(self.T)
        self.assertEqual(self.state_of()[0], 'busy' if busy else 'running')
        self.assert_final_row_at(self.T, self.T - 60 + 60 + usage.FINAL_FIRST_MIN * 60)   # the row's minute ends 59 s on

    def test_a_busy_final_row_with_no_notice_is_reported_as_on_main(self):
        self.no_notice_final_row(True)          # a role at a permission prompt after it set `blocked`

    def test_a_running_final_row_with_no_notice_is_reported_as_on_main(self):
        self.no_notice_final_row(False)

    def test_a_resumed_role_that_finishes_is_reported(self):
        self.resumed_after_job_ended()
        self.add_driver(self.agent_notice(self.T + 700, 'finished', tid='toolu_01SendMessage'))
        os.utime(self.agent_path(), (self.T + 700, self.T + 700))
        self.assert_final_row_at(self.T + 720, self.T + 570 + 300)

    def test_a_resumed_role_that_parks_again_is_held(self):
        self.resumed_after_job_ended()
        self.add_driver(self.agent_notice(self.T + 700, tid='toolu_01SendMessage'))
        os.utime(self.agent_path(), (self.T + 700, self.T + 700))
        self.assertEqual(self.wait_from(self.T + 720, max_sec=3600)[0], 13)

    def test_a_self_woken_final_row_is_held_while_it_works(self):
        os.utime(self.agent_path(), (self.T + 60, self.T + 60))
        self.assertEqual(self.state_of(), ('running', self.T + 60))
        self.assertEqual(self.wait_from(self.T + 600)[0], 13)
        self.assert_final_row_at(self.T + 600, self.T + 60 + usage.HUNG_MIN * 60)

    def test_a_role_woken_after_a_finished_notice_is_not_finished(self):
        self.write_driver([self.agent_notice(self.T, 'finished')])
        self.resume(self.T + 200)
        self.assertEqual(self.state_of(), ('running', self.T + 200))
        self.assertEqual(self.wait_from(self.T + 600)[0], 13)          # the final row
        self.park(row='in_progress', row_ts=ts(BASE))
        self.assertEqual(self.wait_from(self.T + 600)[0], 13)          # and no final=finished

    def test_a_late_write_without_a_turn_leaves_a_finished_role_finished(self):
        self.write_driver([self.agent_notice(self.T, 'finished')])
        self.append_records(self.agent_path(), [{'type': 'data-flow-records', 'records': []}], self.T + 200)
        self.assertEqual(self.state_of(), ('finished', self.T))
        self.assertIn('final=blocked', self.wait_from(self.T + 600)[1])

    def test_a_reused_send_over_the_old_final_row_is_held(self):
        self.write_driver([])
        self.park(row='done', row_ts=ts(BASE - 600))
        self.resume(BASE + 90)
        self.assertEqual(self.wait_from(BASE + 600)[0], 13)

    # -- the recorded timing: rows carry minute precision, and the role set its row seconds before the notice of its
    #    hand-back (11:00:28 and 11:00:42, 11:15:26 and 11:15:37); the journal's reused sends came in the minute of the
    #    old row (10:32, 10:48)
    def park_as_recorded(self, how='waiting'):
        """The row set at T+28 (its timestamp: T's minute), the hand-back's notice at T+42, nothing written since."""
        self.write_driver([self.agent_notice(self.T + 42, how)])
        os.utime(self.agent_path(), (self.T + 42, self.T + 42))
        self.park(row_ts=ts(self.T + 28))

    def test_a_row_from_the_notices_minute_gets_the_ladder_after_a_job_ended_resume(self):
        # F4: the row's minute ended after the notice, so it read as newer than the wake and final=blocked came 5 min
        # after the job-ended CHECKIN (T+870) while the role worked
        self.park_as_recorded()
        self.assertEqual(self.state_of(), ('waiting', self.T + 42))
        self.add_driver(self.end_notice('toolu_M', self.T + 440))
        self.assertIn('final=job-ended', self.wait_from(self.T + 570)[1])
        self.resume(self.T + 600)
        writes = [(t, lambda t=t: self.resume(t)) for t in range(self.T + 720, self.T + 8 * 3600, 120)]
        self.assert_ladder_then_final(self.check_ins(self.T + 600, self.T + 8 * 3600, writes), self.T + 570)

    def test_a_self_woken_row_from_the_notices_minute_is_held_while_it_works(self):
        self.park_as_recorded()
        self.resume(self.T + 100)
        self.assertEqual(self.state_of(), ('running', self.T + 100))
        self.assert_final_row_at(self.T + 100, self.T + 100 + usage.HUNG_MIN * 60)

    def test_a_row_from_the_minute_of_a_finished_notice_the_role_woke_after_is_held(self):
        self.park_as_recorded('finished')
        self.resume(self.T + 200)
        self.assertEqual(self.state_of(), ('running', self.T + 200))
        self.assertEqual(self.wait_from(self.T + 600)[0], 13)

    def test_a_reused_send_in_the_minute_of_the_old_row_is_held(self):
        self.write_driver([])
        self.park(row='done', row_ts=ts(BASE + 10))        # set, returned and sent again in the spawn's minute
        self.resume(BASE + 45)
        self.assertEqual(self.state_of()[0], 'running')
        self.assertEqual(self.wait_from(BASE + 600)[0], 13)

    def test_a_row_from_the_minute_after_the_notices_is_reported_as_usual(self):
        self.park_as_recorded()
        self.resume(self.T + 50)
        self.park(row_ts=ts(self.T + 60))                   # set again after the wake
        self.assert_final_row_at(self.T + 60, self.T + 120 + usage.FINAL_FIRST_MIN * 60)

    def test_a_row_from_the_minute_after_the_spawns_is_reported_as_usual(self):
        self.write_driver([])
        self.park(row_ts=ts(BASE + 60))
        self.resume(BASE + 70)
        self.assert_final_row_at(BASE + 60, BASE + 120 + usage.FINAL_FIRST_MIN * 60)

    def parked_after_two_check_ins(self):
        """An in_progress role with a worktree, two ordinary check-ins made (streak 1), then a `waiting` notice at the
        returned time and a transcript written 60 s after it."""
        wt = os.path.join(self.tmp, 'wt')
        os.makedirs(wt)
        env = dict(os.environ, GIT_AUTHOR_NAME='t', GIT_AUTHOR_EMAIL='t@t', GIT_COMMITTER_NAME='t',
                   GIT_COMMITTER_EMAIL='t@t')
        for args in (('init', '-q'), ('commit', '-q', '--allow-empty', '-m', 'one')):
            subprocess.run(('git', '-c', 'core.hooksPath=/dev/null', '-C', wt) + args, env=env, check=True)
        self.park(row='in_progress', row_ts=ts(BASE))
        TestCheckinProgress.set_worktree(self, wt)
        self.write_driver([])
        os.unlink(self.agent_path())
        self.assertIn('progress=unknown none_streak=0 ', self.wait_from(BASE, max_sec=6 * 3600)[1])
        self.assertIn('progress=none none_streak=1 ', self.wait_from(self.clock.t, max_sec=6 * 3600)[1])
        now = self.clock.t
        self.agent(mtime=now)
        self.write_driver([self.agent_notice(now)])
        os.utime(self.agent_path(), (now + 60, now + 60))
        return now

    def test_a_role_that_woke_and_is_busy_is_progress_none_not_waiting(self):
        now = self.parked_after_two_check_ins()
        self.pending_call(now + 60)
        code, line = self.wait_from(now + 60, max_sec=6 * 3600)
        self.assertEqual(code, 11, line)
        self.assertIn('progress=none none_streak=2 ', line)

    def test_a_role_that_woke_and_went_silent_is_hung(self):
        now = self.parked_after_two_check_ins()
        code, line = self.wait_from(now + 60, max_sec=6 * 3600)
        self.assertEqual((code, self.clock.t - now), (11, 60 + usage.HUNG_MIN * 60), line)
        self.assertIn('interval=20 progress=hung ', line)

    def test_the_agent_transcript_is_read_from_the_last_offset(self):
        cache = {}
        self.assertEqual(usage._own_ids(self.agent_path(), cache)[0], {'toolu_M'})
        off = cache['own'][self.agent_path()][0]
        self.tool_calls(self.agent_path(), ('toolu_N',), self.T)
        with open(self.agent_path(), 'a', encoding="utf-8", newline="\n") as fh:
            fh.write('{"type":"assistant","half "tool_use"')
        self.assertEqual(usage._own_ids(self.agent_path(), cache)[0], {'toolu_M', 'toolu_N'})
        self.assertGreater(cache['own'][self.agent_path()][0], off)
        with open(self.agent_path(), 'w', encoding="utf-8", newline="\n") as fh:
            fh.write('{}\n')
        self.assertEqual(usage._own_ids(self.agent_path(), cache)[0], set())


class TestRefresh(Base):
    def near(self, **kw):
        kw.setdefault('own_last', self.clock.t - 100)
        return est('WARN', 88, e=91, line=95, age5=300, ext=3, **kw)

    def refresh_log(self):
        with open(os.path.join(self.state, 'refresh-log.jsonl'), encoding="utf-8") as fh:
            return [json.loads(l) for l in fh]

    def test_off_without_flag_cold_cache_no_refresh(self):
        self.assertEqual(self.run_wait(lambda: self.near(), sid=SID, max_sec=600)[0], 13)
        self.clock = Clock(BASE)
        self.assertEqual(self.run_wait(lambda: self.near(own_last=self.clock.t - 3000), refresh=True, sid=SID,
                                       max_sec=600)[0], 13)
        self.assertFalse(os.path.exists(os.path.join(self.state, 'refresh-log.jsonl')))

    def test_warm_refresh_logs_and_600s_guard(self):
        code, line = self.run_wait(lambda: self.near(t_sample=BASE + 30), refresh=True, sid=SID)
        self.assertEqual((code, self.clock.t), (12, BASE))
        self.assertTrue(line.startswith('REFRESH state=WARN'))
        rec = self.refresh_log()[-1]
        self.assertEqual((rec['ts'], rec['sid'], rec['est'], rec['line'], rec['fresh_sample_within_120s']),
                         (BASE, SID, 91.0, 95.0, None))
        code, _ = self.run_wait(lambda: self.near(t_sample=BASE + 30), refresh=True, sid=SID, interval=60)
        self.assertEqual((code, self.clock.t), (12, BASE + 600))
        self.assertTrue(self.refresh_log()[1]['fresh_sample_within_120s'])

    def test_ineffective_disables_for_24h(self):
        self.assertEqual(self.run_wait(lambda: self.near(t_sample=BASE - 50), refresh=True, sid=SID)[0], 12)
        code, _ = self.run_wait(lambda: self.near(t_sample=BASE - 50), refresh=True, sid=SID, interval=300,
                                max_sec=86000)
        self.assertEqual(code, 13)
        self.assertIs(self.refresh_log()[1]['fresh_sample_within_120s'], False)
        code, _ = self.run_wait(lambda: self.near(t_sample=BASE - 50), refresh=True, sid=SID, interval=300)
        self.assertEqual(code, 12)
        self.assertGreaterEqual(self.clock.t, BASE + 120 + 86400)


class TestPidfile(Base):
    def read_pid(self):
        with open(self.pidfile(), encoding="utf-8") as fh:
            return fh.read()

    def write_pid(self, pid, owner='-', sid='-'):
        os.makedirs(self.state, exist_ok=True)
        with open(self.pidfile(), 'w', encoding="utf-8", newline="\n") as fh:
            fh.write('%d %s %s %d\n' % (pid, owner, sid, BASE))

    def test_same_owner_is_armed_and_file_untouched(self):
        self.write_pid(777, owner='4242')
        before = self.read_pid()
        code, line = self.run_wait(lambda: est(), owner=4242, alive=lambda p: True)
        self.assertEqual((code, line), (0, 'ARMED pid=777'))
        self.assertEqual(self.read_pid(), before)

    def test_same_sid_is_armed(self):
        self.write_pid(777, sid=SID)
        self.assertEqual(self.run_wait(lambda: est(), sid=SID), (0, 'ARMED pid=777'))

    def test_stale_or_foreign_pidfile_is_replaced(self):
        for is_wait, owner, sid in ((False, '4242', '-'), (True, '9999', '-'), (True, '-', '-')):
            self.write_pid(777, owner=owner, sid=sid)
            self.clock = Clock(BASE)
            code, _ = self.run_wait(lambda: est(), owner=4242 if owner != '-' else None, alive=lambda p: True,
                                    is_wait=lambda p, launch='-': is_wait, max_sec=60)
            self.assertEqual(code, 13)
            self.assertFalse(os.path.exists(self.pidfile()))   # replaced by ours, then ours removed

    def test_superseded_exits_13_within_one_poll_and_leaves_the_file(self):
        self.clock.hooks.append((BASE + 45, lambda: self.write_pid(888, owner='9999')))
        code, line = self.run_wait(lambda: est(), owner=4242, alive=lambda p: True)
        self.assertEqual((code, self.clock.t), (13, BASE + 60))
        self.assertIn('ENDED reason=superseded', line)
        self.assertTrue(self.read_pid().startswith('888 '))

    def test_pidfile_content_while_running(self):
        seen = []
        self.clock.hooks.append((BASE + 1, lambda: seen.append(self.read_pid().split())))
        self.run_wait(lambda: est(), owner=4242, sid=SID, alive=lambda p: True, max_sec=60)
        self.assertEqual(seen[0], [str(os.getpid()), '4242', SID, str(int(BASE))])


class TestScanner(unittest.TestCase):
    def setUp(self):
        self.home = tempfile.mkdtemp(prefix='usage-scan-')
        self.addCleanup(shutil.rmtree, self.home, True)
        self.dir = os.path.join(self.home, 'projects', '-home-u-proj-a')
        os.makedirs(self.dir)
        self.path = os.path.join(self.dir, 'sess-aaaa.jsonl')

    def line(self, n, tok):
        t = time.strftime('%Y-%m-%dT%H:%M:%S.000Z', time.gmtime(time.time() - 600 + n))
        return json.dumps({'type': 'assistant', 'timestamp': t, 'requestId': 'req-%d' % n,
                           'message': {'id': 'm%d' % n, 'model': 'claude-opus-5-5',
                                       'usage': {'input_tokens': tok, 'output_tokens': 10}}}) + '\n'

    def write(self, lines, mode='w'):
        with open(self.path, mode, encoding="utf-8", newline="\n") as fh:
            fh.write(''.join(lines))

    def cost(self, reqs):
        return round(sum(usage.cost(r) for r in reqs), 9)

    def check(self, sc):
        since = time.time() - 3600
        a, _ = sc.scan(self.home, since)
        b, _ = usage.scan(self.home, since)
        self.assertEqual(self.cost(a), self.cost(b))
        return a

    def test_incremental_append_partial_line_truncate_rewrite(self):
        sc = usage.Scanner()
        self.write([self.line(i, 1000) for i in range(5)])
        self.assertEqual(len(self.check(sc)), 5)
        part = self.line(5, 1000)
        self.write([part[:20]], 'a')
        self.assertEqual(len(self.check(sc)), 5)
        self.write([part[20:], self.line(6, 1000)], 'a')
        self.assertEqual(len(self.check(sc)), 7)
        self.write([self.line(i, 5000) for i in range(3)])                     # truncated + rewritten, shorter
        self.assertEqual(len(self.check(sc)), 3)
        self.write([self.line(i, 7000 + i) for i in range(9)])                 # rewritten, longer, same inode
        self.assertEqual(len(self.check(sc)), 9)
        os.unlink(self.path)
        self.write([self.line(i, 3) for i in range(2)])                       # new inode
        self.assertEqual(len(self.check(sc)), 2)


class TestCli(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.mkdtemp(prefix='usage-wait-cli-')
        self.addCleanup(shutil.rmtree, self.tmp, True)
        self.home = os.path.join(self.tmp, 'home')
        self.state = os.path.join(self.tmp, 'state')
        os.makedirs(self.home)
        now = int(time.time())
        with open(os.path.join(self.home, '.statusline-usage-log'), 'w', encoding="utf-8", newline="\n") as fh:
            fh.write('%d 10 %d - - %s\n' % (now - 5, now + 3 * 3600, SID))
        self.env = dict(os.environ, ORCH_USAGE_HOME=self.home, ORCH_USAGE_STATE=self.state,
                        ORCH_DIR=os.path.join(self.tmp, 'orch'))
        for k in ('CLAUDE_PID', 'CLAUDE_CODE_SESSION_ID', 'ORCH_USAGE_CMD'):
            self.env.pop(k, None)

    def main(self, *argv):
        out, err = io.StringIO(), io.StringIO()
        with mock.patch.dict(os.environ, self.env, clear=True), contextlib.redirect_stdout(out), \
                contextlib.redirect_stderr(err):
            rc = cli.main(list(argv))
        return rc, out.getvalue(), err.getvalue()

    def test_interval_max_runs_to_ended(self):
        t = time.time()
        rc, out, _ = self.main('usage', 'wait', '--interval', '0.05', '--max', '1')
        self.assertEqual(rc, 13)
        self.assertTrue(out.startswith('ENDED reason=max state=OK 5h=10 '))
        self.assertEqual(len(out.splitlines()), 1)
        self.assertLess(time.time() - t, 1.8)
        self.assertEqual(os.listdir(self.state) if os.path.isdir(self.state) else [], [])

    def test_after_reset_on_stale_stop_sample_resets(self):
        # the 2026-11-12 incident through the real log reader: the last sample is a 4482 s old STOP (95%) whose
        # reset_5h passed a second ago; a wait launched now used to stay silent until --max
        now = int(time.time())
        with open(os.path.join(self.home, '.statusline-usage-log'), 'w', encoding="utf-8", newline="\n") as fh:
            fh.write('%d 95 %d - - %s\n' % (now - 4482, now - 1, SID))
        t = time.time()
        rc, out, _ = self.main('usage', 'wait', '--interval', '0.05', '--max', '2', '--parent-pid', str(os.getpid()))
        self.assertEqual(rc, 10, out)
        self.assertTrue(out.startswith('RESET reason=rolled state=OK 5h=0 '), out)
        self.assertLess(time.time() - t, 1.5)
        self.assertEqual(os.listdir(self.state) if os.path.isdir(self.state) else [], [])

    def test_unresolvable_task_bad_args_and_launch_errors_are_4(self):
        rc, out, _ = self.main('-t', 'no-such-task', 'usage', 'wait', '--max', '1')
        self.assertEqual(rc, 4)
        self.assertIn('reason=task-unresolved', out)
        rc, out, _ = self.main('usage', 'wait', '--line', '0')
        self.assertEqual((rc, out.startswith('UNKNOWN ')), (4, True))
        with mock.patch.object(usage, 'safe_estimate', side_effect=RuntimeError('boom')):
            rc, out, _ = self.main('usage', 'wait', '--max', '1')
        self.assertEqual(rc, 4)
        self.assertIn('reason=RuntimeError', out)
        rc, out, _ = self.main('usage', 'wait', '--parent-pid', '999999', '--max', '1')
        self.assertEqual(rc, 4)
        self.assertIn('reason=parent-dead', out)
        self.assertEqual(os.listdir(self.state) if os.path.isdir(self.state) else [], [])

    def test_argparse_error_is_1(self):
        rc, _, err = self.main('usage', 'wait', '--interval')
        self.assertEqual(rc, 1)

    def test_armed_second_wait_and_sigterm_removes_pidfile(self):
        argv = [sys.executable, ORCH, 'usage', 'wait', '--interval', '0.05', '--max', '20',
                '--parent-pid', str(os.getpid()), '--session', SID]
        a = subprocess.Popen(argv, env=self.env, stdout=subprocess.PIPE, encoding="utf-8", errors="replace")
        try:
            pidfile = usage.pidfile_path(self.state, 'session-' + SID)
            deadline = time.time() + 5
            while not os.path.exists(pidfile) and time.time() < deadline:
                time.sleep(0.02)
            self.assertTrue(os.path.exists(pidfile))
            b = subprocess.run(argv, env=self.env, stdout=subprocess.PIPE, encoding="utf-8", errors="replace", timeout=10)
            self.assertEqual((b.returncode, b.stdout.strip()), (0, 'ARMED pid=%d' % a.pid))
            if os.name == 'nt':
                # Windows delivers no SIGTERM to another process: send_signal is TerminateProcess, no handler runs
                # and the pidfile stays. A left pidfile of a dead wait is not armed.
                a.kill()
                a.wait(timeout=5)
                self.assertIsNone(usage.wait_armed(self.state, 'session-' + SID))
                return
            a.send_signal(signal.SIGTERM)
            self.assertEqual(a.wait(timeout=5), 143)
            self.assertFalse(os.path.exists(pidfile))
        finally:
            if a.poll() is None:
                a.kill()
                a.wait()
            a.stdout.close()


if __name__ == '__main__':
    unittest.main()
