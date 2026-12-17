import unittest

from service.alarm_state import effective_accidents, should_log_pump_working


class EffectiveAccidentsTest(unittest.TestCase):
    def test_defective_pump_suppressed_below_3a(self):
        self.assertEqual(effective_accidents(2, 2.9), 0)

    def test_defective_pump_kept_at_3a(self):
        self.assertEqual(effective_accidents(2, 3.0), 2)
        self.assertEqual(effective_accidents(2, 3.1), 2)

    def test_combined_reduced_to_high_current_below_3a(self):
        self.assertEqual(effective_accidents(3, 2.9), 1)

    def test_combined_kept_at_3a(self):
        self.assertEqual(effective_accidents(3, 3.0), 3)
        self.assertEqual(effective_accidents(3, 3.1), 3)

    def test_high_current_unchanged(self):
        self.assertEqual(effective_accidents(1, 1.0), 1)

    def test_zero_and_unknown_unchanged(self):
        self.assertEqual(effective_accidents(0, 3.0), 0)
        self.assertEqual(effective_accidents(9, 3.0), 9)


    def test_disabled_returns_zero(self):
        self.assertEqual(effective_accidents(1, 5.0, enabled=False), 0)
        self.assertEqual(effective_accidents(2, 5.0, enabled=False), 0)
        self.assertEqual(effective_accidents(3, 5.0, enabled=False), 0)


    def test_pump_working_log_threshold_and_disable(self):
        self.assertFalse(should_log_pump_working(2.9))
        self.assertTrue(should_log_pump_working(3.0))
        self.assertTrue(should_log_pump_working(3.1))
        self.assertFalse(should_log_pump_working(5.0, enabled=False))


if __name__ == "__main__":
    unittest.main()
