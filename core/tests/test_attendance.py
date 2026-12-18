"""Unit tests for exact, configurable attendance-safety calculations."""

import unittest

from pulsecli.attendance import calculate_safety


class AttendanceSafetyTests(unittest.TestCase):
    def test_exactly_at_85_percent_cannot_skip(self) -> None:
        result = calculate_safety(attended=17, total=20, target=85)
        self.assertEqual(result.skips_available, 0)
        self.assertIsNone(result.consecutive_attends_needed)

    def test_calculates_maximum_safe_skips(self) -> None:
        result = calculate_safety(attended=90, total=100, target=85)
        self.assertEqual(result.skips_available, 5)

    def test_calculates_attends_needed_to_recover(self) -> None:
        result = calculate_safety(attended=8, total=10, target=85)
        self.assertEqual(result.consecutive_attends_needed, 4)

    def test_75_percent_boundary(self) -> None:
        result = calculate_safety(attended=15, total=20, target=75)
        self.assertEqual(result.skips_available, 0)

    def test_exact_threshold_never_reports_one_safe_skip(self) -> None:
        for target, attended, total in ((85, 17, 20), (75, 3, 4), (80, 4, 5)):
            with self.subTest(target=target):
                result = calculate_safety(attended, total, target)
                self.assertEqual(result.skips_available, 0)

    def test_configurable_target_is_supported(self) -> None:
        result = calculate_safety(attended=80, total=100, target=80)
        self.assertEqual(result.skips_available, 0)
        result_below = calculate_safety(attended=79, total=100, target=80)
        self.assertEqual(result_below.consecutive_attends_needed, 5)

    def test_no_classes_has_no_skip_allowance_or_recovery_claim(self) -> None:
        result = calculate_safety(attended=0, total=0, target=85)
        self.assertTrue(result.no_data)
        self.assertIsNone(result.skips_available)
        self.assertIsNone(result.consecutive_attends_needed)

    def test_rejects_invalid_counts(self) -> None:
        for attended, total in ((11, 10), (-1, 10), (0, -1)):
            with self.subTest(attended=attended, total=total):
                with self.assertRaises(ValueError):
                    calculate_safety(attended, total, 85)

    def test_rejects_non_integer_inputs(self) -> None:
        for attended, total, target in ((8.5, 10, 85), (8, 10.5, 85), (8, 10, 85.5), (True, 10, 85)):
            with self.subTest(attended=attended, total=total, target=target):
                with self.assertRaises(ValueError):
                    calculate_safety(attended, total, target)

    def test_rejects_targets_outside_calculable_range(self) -> None:
        for target in (0, 100, 110):
            with self.subTest(target=target):
                with self.assertRaises(ValueError):
                    calculate_safety(9, 10, target)


if __name__ == "__main__":
    unittest.main()
