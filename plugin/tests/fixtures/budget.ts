// How long a test of a suite that drives the engine (orch-pane, format-view) may run before it fails.
//
// These tests move a mock clock through the engine's timers (polls, animation ticks, a fake run's time limit), which is
// CPU-bound work: ~0.1 s for most and up to ~3.4 s for the heaviest on a quiet machine. scripts/check.py runs them
// beside the Python suite, and other sessions may load the machine as well: beside the Python suite alone a test took
// up to 8x its quiet time, and a load average of 77 on 10 cores has been seen. The kit's 5 s default is no budget such
// a run keeps, so every test gets TEST_MS, at least 20x the quiet time of any test under 1.5 s. A test that takes
// longer than that alone carries `{ timeoutMs: SLOW_TEST_MS }`.
import { test as kitTest } from 'claude-code/testing'
import type { TestRest } from 'claude-code/testing'

export const TEST_MS = 30000
export const SLOW_TEST_MS = 60000

// The kit's `test`, with TEST_MS unless the test's own options say otherwise.
export function test(name: string, ...rest: TestRest): void {
  if (rest.length === 2) kitTest(name, { timeoutMs: TEST_MS, ...rest[0] }, rest[1])
  else kitTest(name, { timeoutMs: TEST_MS }, rest[0])
}
