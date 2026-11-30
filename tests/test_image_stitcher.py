import tempfile
import unittest
from pathlib import Path

import cv2
import numpy as np

from image_stitcher import ImageStitcher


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

    def test_moving_camera_uses_texture_outside_smooth_crops(self):
        scene = np.full((340, 1000), 145, dtype=np.uint8)
        scene[:160] = cv2.cvtColor(self.scene[:160, :1000], cv2.COLOR_BGR2GRAY)
        ids = []
        for shift, x in ((0, 95), (180, 70), (360, 110)):
            context = scene[:, shift:shift + 640].copy()
            crop = cv2.cvtColor(context[170:320, x:x + 350], cv2.COLOR_GRAY2BGR)
            ids.append(self.stitcher.add_image(crop, (640, 340, x, 170), context))
        result, error = self.stitcher.stitch(ids)
        self.assertIsNotNone(result, error)
        self.assertEqual(result.shape, (150, 725, 3))
        self.assertTrue(np.all(result > 140))

    def test_moving_camera_rejects_geometry_without_crop_overlap(self):
        scene = np.full((340, 1040), 145, dtype=np.uint8)
        scene[:160] = cv2.cvtColor(self.scene[:160, :1040], cv2.COLOR_BGR2GRAY)
        ids = []
        for shift in (0, 400):
            context = scene[:, shift:shift + 640].copy()
            crop = cv2.cvtColor(context[170:320, 95:445], cv2.COLOR_GRAY2BGR)
            ids.append(self.stitcher.add_image(crop, (640, 340, 95, 170), context))
        result, error = self.stitcher.stitch(ids)
        self.assertIsNone(result)
        self.assertIn('позициях 2.', error)

    def test_perspective_alignment_preserves_all_tilted_frames(self):
        left = self.scene[:440, :670]
        right = self.scene[:440, 450:1120]
        height, width = right.shape[:2]
        original = np.float32([[0, 0], [width - 1, 0], [width - 1, height - 1], [0, height - 1]])
        tilted = np.float32([[12, 40], [width - 35, 8], [width - 3, height - 20], [50, height - 4]])
        right = cv2.warpPerspective(right, cv2.getPerspectiveTransform(original, tilted), (width, height))
        transforms = self.stitcher._register_frames([left, right], [(None, None)] * 2)
        self.assertIn(1, transforms)
        self.assertGreater(np.max(np.abs(transforms[1][2, :2])), 1e-5)
        result, error = self.stitch([left, right])
        self.assertIsNotNone(result, error)
        self.assertGreater(result.shape[1], 1100)
