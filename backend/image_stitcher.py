# backend/image_stitcher.py
import cv2
import numpy as np
import logging
from datetime import datetime
import os
from threading import Lock
from uuid import uuid4

logger = logging.getLogger(__name__)

class ImageStitcher:
    MAX_RESULT_PIXELS = 24_000_000

    def __init__(self, output_dir='stitched'):
        self.images = {}
        self.lock = Lock()
        self.output_dir = output_dir
        os.makedirs(output_dir, exist_ok=True)
        logger.info(f"ImageStitcher initialized, output dir: {output_dir}")
    
    def add_image(self, frame):
        frame_id = uuid4().hex
        with self.lock:
            self.images[frame_id] = frame.copy()
        return frame_id

    def get_ids(self):
        with self.lock:
            return list(self.images)

    def get_image(self, frame_id):
        with self.lock:
            return self.images.get(frame_id)

    def remove_image(self, frame_id):
        with self.lock:
            return self.images.pop(frame_id, None) is not None

    def stitch(self, frame_ids=None):
        with self.lock:
            images = list(self.images.values()) if frame_ids is None else [
                self.images[frame_id] for frame_id in frame_ids
            ]

        if len(images) < 2:
            return None, "Нужно минимум два кадра"

        try:
            transforms = self._register_frames(images)
            missing = [str(index + 1) for index in range(len(images)) if index not in transforms]
            if missing:
                return None, (
                    f"Не удалось совместить кадры в позициях {', '.join(missing)}. "
                    "Добавьте промежуточные снимки с перекрытием или исключите эти кадры."
                )
            stitched = self._compose(images, transforms)
        except (ValueError, cv2.error) as error:
            logger.warning("Automatic stitching failed: %s", error)
            return None, "Не удалось совместить кадры. Проверьте перекрытие и масштаб снимков."

        try:
            return stitched, self._save_image(stitched, 'auto')
        except (OSError, cv2.error) as error:
            logger.exception("Could not save stitched JPEG")
            raise OSError("Не удалось сохранить результат склейки") from error

    def _register_frames(self, images):
        sift = cv2.SIFT_create(nfeatures=3500)
        features = [sift.detectAndCompute(cv2.cvtColor(image, cv2.COLOR_BGR2GRAY), None)
                    for image in images]
        matcher = cv2.BFMatcher(cv2.NORM_L2)
        transforms = {0: np.eye(3)}
        pending = set(range(1, len(images)))
        attempted = set()

        while pending:
            pairs = sorted((abs(index - anchor), index, anchor)
                           for index in pending for anchor in transforms
                           if (index, anchor) not in attempted)
            for _, index, anchor in pairs:
                attempted.add((index, anchor))
                affine = self._match_frames(matcher, features[index], features[anchor])
                if affine is not None:
                    transforms[index] = transforms[anchor] @ np.vstack((affine, [0, 0, 1]))
                    pending.remove(index)
                    break
            else:
                break
        return transforms

    def _match_frames(self, matcher, source, target):
        source_points, source_descriptors = source
        target_points, target_descriptors = target
        if source_descriptors is None or target_descriptors is None:
            return None

        neighbors = matcher.knnMatch(source_descriptors, target_descriptors, k=2)
        # Keep a single correspondence for each target feature.
        matches = {}
        for pair in neighbors:
            if len(pair) == 2 and pair[0].distance < 0.75 * pair[1].distance:
                match = pair[0]
                previous = matches.get(match.trainIdx)
                if previous is None or match.distance < previous.distance:
                    matches[match.trainIdx] = match
        if len(matches) < 8:
            return None

        src = np.float32([source_points[m.queryIdx].pt for m in matches.values()])
        dst = np.float32([target_points[m.trainIdx].pt for m in matches.values()])
        affine, inliers = cv2.estimateAffinePartial2D(src, dst, method=cv2.RANSAC, ransacReprojThreshold=3)
        if affine is None:
            return None
        accepted = inliers.ravel().astype(bool)
        if accepted.sum() < max(8, len(matches) * 0.35):
            return None
        spread = np.ptp(src[accepted], axis=0)
        if spread.max() < 24 or spread.min() < 6:
            return None
        scale = np.hypot(*affine[:, 0])
        return affine if 0.5 <= scale <= 2.0 else None

    def _compose(self, images, transforms):
        bounds = []
        for index, image in enumerate(images):
            height, width = image.shape[:2]
            corners = np.float32([[0, 0], [width, 0], [width, height], [0, height]])
            projected = cv2.transform(corners[None], transforms[index][:2])[0]
            # Snap numeric noise around exact pixel boundaries.
            bounds.append((np.floor(projected.min(axis=0) + 1e-4).astype(int),
                           np.ceil(projected.max(axis=0) - 1e-4).astype(int)))

        origin = np.min([start for start, _ in bounds], axis=0)
        end = np.max([stop for _, stop in bounds], axis=0)
        width, height = map(int, end - origin)
        if min(width, height) <= 0 or width * height > self.MAX_RESULT_PIXELS:
            raise ValueError("Result canvas is outside supported dimensions")

        pixels = np.zeros((height, width, 3), dtype=np.float32)
        weights = np.zeros((height, width), dtype=np.float32)
        for index, image in enumerate(images):
            start, stop = bounds[index]
            x, y = start - origin
            w, h = map(int, stop - start)
            affine = transforms[index][:2].copy()
            affine[:, 2] -= start
            rows, cols = image.shape[:2]
            # Feather only the edges and keep positive weights on the full footprint.
            dx = np.minimum(np.arange(cols) + 1, cols - np.arange(cols))
            dy = np.minimum(np.arange(rows) + 1, rows - np.arange(rows))
            weight = np.minimum(np.minimum(dx[None, :], dy[:, None]), 48).astype(np.float32) / 48
            region = np.s_[y:y+h, x:x+w]
            weights[region] += cv2.warpAffine(weight, affine, (w, h))
            pixels[region] += cv2.warpAffine(image * weight[:, :, None], affine, (w, h))

        np.divide(pixels, np.maximum(weights[:, :, None], 1e-8), out=pixels)
        return np.clip(pixels, 0, 255, out=pixels).astype(np.uint8)

    def _save_image(self, image, method):
        timestamp = datetime.now().strftime('%Y%m%d_%H%M%S_%f')
        filename = f"welding_{method}_{timestamp}.jpg"
        filepath = os.path.join(self.output_dir, filename)
        if not cv2.imwrite(filepath, image, [cv2.IMWRITE_JPEG_QUALITY, 95]):
            raise OSError("Не удалось сохранить JPEG")
        return filepath
    
    def clear(self):
        with self.lock:
            self.images.clear()

    def get_count(self):
        with self.lock:
            return len(self.images)
