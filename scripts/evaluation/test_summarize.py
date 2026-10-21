import unittest

from summarize import compare, parse_measurements


class MeasurementTest(unittest.TestCase):
    def test_micro_has_no_linux_clock_correction(self):
        text = "***PF LOW_CONTENTION***\n<#)<+< RESULTS of 4 threads >+>(#>\nAvg Lat (ns): " + "1000 " * 32
        self.assertEqual(list(parse_measurements(text, "micro_x86")),
                         [("PF LOW_CONTENTION", 4, "throughput", "ops/us", 4.0)])

    def test_truncated_micro_rejected(self):
        with self.assertRaises(ValueError):
            list(parse_measurements("***PF***\n<#)<+< RESULTS of 1 threads >+>(#>\nAvg Lat (ns): 10 20", "micro_x86"))

    def test_all_jvm_repeats_retained(self):
        block = "***TEST_START***\nUsing 8 threads\nTime consumed: 12300000 ns\n***TEST_END***"
        self.assertEqual(len(list(parse_measurements(block + block, "jvm"))), 2)

    def test_truncated_macro_not_counted(self):
        self.assertEqual(list(parse_measurements("***TEST_START***\nUsing 1 threads\nTime consumed: 1 ns", "jvm")), [])

    def test_direction_and_insufficient_trials(self):
        self.assertEqual(compare([2] * 5, 1, "throughput", 5)["status"], "not_worse")
        self.assertEqual(compare([2] * 5, 1, "latency", 5)["status"], "regression")
        self.assertEqual(compare([2], 1, "throughput", 5)["status"], "insufficient_trials")

    def test_lmbench_native_units_are_not_plot_label(self):
        self.assertEqual(list(parse_measurements("Process fork+exit: 183.4 microseconds", "lmbench")),
                         [("fork", 1, "latency", "us", 183.4)])


if __name__ == "__main__":
    unittest.main()
