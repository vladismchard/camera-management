import cv2
import numpy as np

class FocusDetector:
    MIN_SAMPLES = 5
    MAX_SAMPLES = 20
    AUTO_FRACTION = 0.65

    def __init__(self, base_threshold=100.0, sensitivity=1.0):
        self.base_threshold = base_threshold
        self.sensitivity = sensitivity
        self.variance_history = []
        self.last_check = None

    def set_threshold(self, base_threshold, sensitivity=None):
        self.base_threshold = base_threshold
        if sensitivity is not None and sensitivity != self.sensitivity:
            self.sensitivity = sensitivity
            self.clear_history()
        self.last_check = None

    def get_threshold_config(self):
        return {
            'base_threshold': float(self.base_threshold),
            'sensitivity': float(self.sensitivity),
            'auto_threshold': self.sensitivity > 0,
        }

    def calculate_variance(self, frame):
        gray = cv2.cvtColor(frame, cv2.COLOR_BGR2GRAY)
        return cv2.Laplacian(gray, cv2.CV_64F).var()

    def check_focus(self, frame, *, sample=True):
        variance = float(self.calculate_variance(frame))
        history = self.variance_history
        auto = self.sensitivity > 0
        calibrating = auto and len(history) < self.MIN_SAMPLES
        if auto and not calibrating:
            threshold = float(np.percentile(history, 90)) * self.AUTO_FRACTION
        else:
            threshold = None if calibrating else float(self.base_threshold)

        result = {
            'variance': variance,
            'is_focused': threshold is not None and variance > threshold,
            'adaptive_threshold': threshold,
            'calibrating': calibrating,
            'avg_variance': float(np.mean(history)) if history else variance,
        }
        if sample:
            history.append(variance)
            if len(history) > self.MAX_SAMPLES:
                history.pop(0)
            self.last_check = result
        return result

    def get_metrics(self):
        result = self.last_check
        return {
            **self.get_threshold_config(),
            'current_variance': result['variance'] if result else 0.0,
            'avg_variance': result['avg_variance'] if result else 0.0,
            'adaptive_threshold': result['adaptive_threshold'] if result else (
                None if self.sensitivity > 0 else self.base_threshold
            ),
            'is_focused': result['is_focused'] if result else False,
            'calibrating': result['calibrating'] if result else self.sensitivity > 0,
            'history_size': len(self.variance_history),
            'history': self.variance_history[-20:],
        }

    def clear_history(self):
        self.variance_history.clear()
        self.last_check = None
