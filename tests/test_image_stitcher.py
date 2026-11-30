import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

import cv2
import numpy as np

from image_stitcher import ImageStitcher, MARKER_DICTIONARY


class ImageStitcherTests(unittest.TestCase):
    def setUp(self):
        self.output = tempfile.TemporaryDirectory()
        self.addCleanup(self.output.cleanup)
        self.stitcher = ImageStitcher(self.output.name)
        rng = np.random.default_rng(182)
        texture = rng.integers(25, 230, (600, 1120, 3), dtype=np.uint8)
        self.scene = cv2.GaussianBlur(texture, (5, 5), 0.8)

    def stitch(self, frames):
        return self.stitcher.stitch([self.stitcher.add_image(frame) for frame in frames])

    def test_all_horizontal_ends_remain_with_frames_out_of_order(self):
        result, path = self.stitch([
            self.scene[:360, 630:1120],
            self.scene[:360, :490],
            self.scene[:360, 210:700],
            self.scene[:360, 420:910],
        ])
        self.assertIsNotNone(result, path)
        self.assertTrue(Path(path).is_file())
        self.assertGreaterEqual(result.shape[1], 1118)
        self.assertLessEqual(result.shape[1], 1123)
        for x, expected_x in ((20, 20), (result.shape[1] - 20, 1100)):
            expected = self.scene[55:82, expected_x:expected_x + 12]
            vicinity = result[52:85, x - 3:x + 15]
            correlation = cv2.matchTemplate(vicinity, expected, cv2.TM_CCOEFF_NORMED)
            self.assertGreater(correlation.max(), 0.9)

    def test_vertical_capture_keeps_top_and_bottom(self):
        result, error = self.stitch([self.scene[:380, :440], self.scene[220:, :440]])
        self.assertIsNotNone(result, error)
        self.assertGreaterEqual(result.shape[0], 598)
        self.assertLessEqual(result.shape[0], 603)

    def test_translation_aligns_low_texture_frames(self):
        rng = np.random.default_rng(47)
        pattern = rng.integers(12, 243, (1, 1134), dtype=np.uint8)
        scene = np.repeat(pattern, 229, axis=0).astype(np.float32)
        scene += 6 * cv2.GaussianBlur(rng.normal(size=scene.shape), (5, 5), 1.1)
        scene = np.clip(scene, 0, 255).astype(np.uint8)
        frames = [cv2.cvtColor(scene[:, x:x + 408], cv2.COLOR_GRAY2BGR)
                  for x in (0, 225, 332, 555, 726)]
        result, error = self.stitch(frames)
        self.assertIsNotNone(result, error)
        self.assertEqual(result.shape[:2], scene.shape)

    def test_disconnected_frame_is_reported_and_no_partial_file_is_saved(self):
        result, error = self.stitch([
            self.scene[:360, :490],
            np.full((360, 490, 3), 128, dtype=np.uint8),
            self.scene[:360, 210:700],
        ])
        self.assertIsNone(result)
        self.assertIn('позициях 2.', error)
        self.assertEqual(list(Path(self.output.name).glob('*.jpg')), [])

    def test_unchanged_scene_stitches_featureless_metal_automatically(self):
        scene = np.full((229, 900, 3), 145, dtype=np.uint8)
        reference = np.full((90, 160), 145, dtype=np.uint8)
        ids = [self.stitcher.add_image(scene[:, x:x + 408], (900, 229, x, 0), reference)
               for x in (492, 0, 250)]
        result, error = self.stitcher.stitch(ids)
        self.assertIsNotNone(result, error)
        self.assertEqual(result.shape, scene.shape)

    def test_unchanged_scene_reports_gap_between_crops(self):
        frame = np.full((200, 250, 3), 145, dtype=np.uint8)
        reference = np.full((90, 160), 145, dtype=np.uint8)
        ids = [self.stitcher.add_image(frame, (900, 200, x, 0), reference) for x in (0, 300)]
        result, error = self.stitcher.stitch(ids)
        self.assertIsNone(result)
        self.assertIn('позициях 2.', error)

    def test_moving_camera_aligns_smooth_surface_using_shared_markers(self):
        scene = np.full((340, 960), 235, dtype=np.uint8)
        dictionary = cv2.aruco.getPredefinedDictionary(MARKER_DICTIONARY)
        for key, x in enumerate((355, 625)):
            scene[125:193, x:x+68] = cv2.aruco.generateImageMarker(dictionary, key, 68)
        frames = [scene[:, :510], scene[:, 250:760], scene[:, 450:]]
        frames[1] = cv2.warpAffine(frames[1], cv2.getRotationMatrix2D((255, 170), 3, 1.0),
                                   (510, 340), borderValue=235)
        with (
            patch.object(self.stitcher, '_match_translation', return_value=None),
            patch.object(self.stitcher, '_match_frames', return_value=None),
        ):
            ids = [self.stitcher.add_image(cv2.cvtColor(frame, cv2.COLOR_GRAY2BGR),
                                          (1280, 720, index * 20, 0),
                                          np.full((90, 160), 40 + index * 20, dtype=np.uint8))
                   for index, frame in enumerate(frames)]
            result, error = self.stitcher.stitch(ids)
        self.assertIsNotNone(result, error)
        self.assertGreaterEqual(result.shape[1], 955)
        self.assertLessEqual(result.shape[1], 980)
