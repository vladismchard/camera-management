import unittest
from unittest.mock import patch

from focus_detector import FocusDetector


class FocusDetectorTests(unittest.TestCase):
    def test_auto_threshold_uses_previous_measurements_and_restarts_after_zoom(self):
        detector = FocusDetector()
        with patch.object(detector, 'calculate_variance', side_effect=[20.0] * 5 + [8.0, 20.0, 12.0]):
            for _ in range(5):
                self.assertTrue(detector.check_focus(None)['calibrating'])
            blurred = detector.check_focus(None)
            self.assertEqual(blurred['adaptive_threshold'], 13.0)
            self.assertFalse(blurred['is_focused'])
            self.assertTrue(detector.check_focus(None)['is_focused'])
            detector.clear_history()
            self.assertTrue(detector.check_focus(None)['calibrating'])

    def test_manual_threshold_still_uses_configured_value(self):
        detector = FocusDetector(base_threshold=50, sensitivity=0)
        with patch.object(detector, 'calculate_variance', return_value=35.0):
            result = detector.check_focus(None)
        self.assertEqual(result['adaptive_threshold'], 50)
        self.assertFalse(result['is_focused'])

    def test_capture_does_not_train_threshold_and_low_scores_can_pass(self):
        detector = FocusDetector()
        with patch.object(detector, 'calculate_variance', return_value=0.5):
            for _ in range(8):
                self.assertTrue(detector.check_focus(None, sample=False)['calibrating'])
            self.assertEqual(detector.get_metrics()['history_size'], 0)
            for _ in range(5):
                detector.check_focus(None)
            result = detector.check_focus(None, sample=False)
        self.assertAlmostEqual(result['adaptive_threshold'], 0.325)
        self.assertTrue(result['is_focused'])
        self.assertEqual(detector.get_metrics()['history_size'], 5)
