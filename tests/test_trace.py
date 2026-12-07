import unittest
from bench.trace import analyze


class WindowTests(unittest.TestCase):
    def test_wakeup_migration_preemption_and_unrelated_tasks(self):
        def line(cpu, us, kind, fields):
            return f" worker-8 [{cpu:03}] d..2.  1.{us:06}: sched_{kind}: {fields}"
        events = [
            line(0, 2, "wakeup", "pid=9 target_cpu=0"),
            line(0, 4, "wakeup", "pid=8 target_cpu=1"),
            line(0, 6, "migrate_task", "pid=8 orig_cpu=1 dest_cpu=0"),
            line(0, 8, "switch", "prev_pid=3 prev_state=S next_pid=8"),
            line(0, 10, "switch", "prev_pid=8 prev_state=R+ next_pid=3"),
            line(0, 15, "switch", "prev_pid=3 prev_state=S next_pid=8"),
            line(0, 18, "wakeup", "pid=10 target_cpu=0"),
            line(0, 21, "switch", "prev_pid=8 prev_state=S next_pid=10"),
        ]
        metrics = analyze(events, {8, 10}, 2, 10**9, 10**9 + 20_000)
        self.assertEqual(metrics["wake_samples"], 1)
        self.assertEqual(metrics["wakeup_us"]["p99"], 4)
        self.assertEqual(metrics["runnable_samples"], 2)
        self.assertEqual(metrics["runnable_us"]["p99"], 5)
        self.assertAlmostEqual(metrics["mean_queue_spread"], 11/20)

    def test_left_censor(self):
        lines = [" w [000] ... 1.000001: sched_wakeup: pid=5 target_cpu=0",
                 " w [000] ... 1.001000: sched_switch: prev_pid=2 prev_state=S next_pid=5"]
        m = analyze(lines, {5}, 1, 10**9 + 100_000, 10**9 + 2_000_000)
        self.assertEqual(m["wake_samples"], 0)
        self.assertIsNone(m["wakeup_us"]["p95"])
        self.assertEqual(m["mean_queue_spread"], 0)
