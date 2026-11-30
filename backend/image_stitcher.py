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
        self.capture_areas = {}
        self.lock = Lock()
        self.output_dir = output_dir
        os.makedirs(output_dir, exist_ok=True)
        logger.info(f"ImageStitcher initialized, output dir: {output_dir}")
    
    def add_image(self, frame, capture_area=None, scene_reference=None):
        frame_id = uuid4().hex
        with self.lock:
            self.images[frame_id] = frame.copy()
            self.capture_areas[frame_id] = (capture_area, scene_reference)
        return frame_id

    def get_ids(self):
        with self.lock:
            return list(self.images)

    def get_image(self, frame_id):
        with self.lock:
            return self.images.get(frame_id)

    def remove_image(self, frame_id):
        with self.lock:
            self.capture_areas.pop(frame_id, None)
            return self.images.pop(frame_id, None) is not None

    def stitch(self, frame_ids=None):
        with self.lock:
            ids = list(self.images) if frame_ids is None else frame_ids
            images = [self.images[frame_id] for frame_id in ids]
            captures = [self.capture_areas[frame_id] for frame_id in ids]

        if len(images) < 2:
            return None, "Нужно минимум два кадра"

        try:
            transforms = self._register_capture_positions(images, captures)
            if len(transforms) != len(images):
                transforms = self._register_frames(images, captures)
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

    def _register_capture_positions(self, images, captures):
        areas, references = zip(*captures)
        if (any(area is None or reference is None for area, reference in captures)
                or len({area[:2] for area in areas}) != 1
                or len({area[2:] for area in areas}) < 2):
            return {}
        first = cv2.resize(references[0], (160, 90), interpolation=cv2.INTER_AREA)
        for reference in references[1:]:
            difference = cv2.absdiff(first, cv2.resize(reference, (160, 90), interpolation=cv2.INTER_AREA))
            if difference.mean() > 2.5 or np.percentile(difference, 95) > 8:
                return {}

        # Captured crops use original sensor pixels, without resizing.
        transforms = {0: np.eye(3)}
        neighbors = [0]
        for anchor in neighbors:
            _, _, ax, ay = areas[anchor]
            ah, aw = images[anchor].shape[:2]
            for index, ((_, _, x, y), image) in enumerate(zip(areas, images)):
                if index in transforms:
                    continue
                h, w = image.shape[:2]
                if min(ax + aw, x + w) > max(ax, x) and min(ay + ah, y + h) > max(ay, y):
                    transforms[index] = np.array([[1, 0, x - areas[0][2]],
                                                  [0, 1, y - areas[0][3]],
                                                  [0, 0, 1]], dtype=float)
                    neighbors.append(index)
        return transforms

    def _register_frames(self, images, captures):
        gray = [cv2.cvtColor(image, cv2.COLOR_BGR2GRAY) for image in images]
        sift = cv2.SIFT_create(nfeatures=3500)
        features = {}
        reference_features = {}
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
                affine = self._match_pair(gray, features, sift, matcher, index, anchor)
                if affine is None:
                    affine = self._match_capture_context(
                        images, captures, reference_features, sift, matcher, index, anchor
                    )
                if affine is not None:
                    transforms[index] = transforms[anchor] @ affine
                    pending.remove(index)
                    break
            else:
                break
        return transforms

    def _match_pair(self, views, features, sift, matcher, source, target):
        affine = self._match_translation(views[source], views[target])
        if affine is not None:
            return np.vstack((affine, [0, 0, 1]))
        for index in (source, target):
            if index not in features:
                features[index] = sift.detectAndCompute(views[index], None)
        return self._match_frames(matcher, features[source], features[target],
                                  views[source].shape, views[target].shape)

    def _match_capture_context(self, images, captures, features, sift, matcher, source, target):
        source_area, source_view = captures[source]
        target_area, target_view = captures[target]
        if any(value is None for value in (source_area, source_view, target_area, target_view)):
            return None
        if all(images[index].shape[:2] == captures[index][0][:2][::-1] for index in (source, target)):
            return None
        views = {source: source_view, target: target_view}
        affine = self._match_pair(views, features, sift, matcher, source, target)
        if affine is None:
            return None

        # Convert crop pixels to context pixels before matching, then back to
        # the target crop's coordinate system.
        crop_to_view = []
        for (width, height, x, y), view in ((source_area, source_view), (target_area, target_view)):
            sx, sy = view.shape[1] / width, view.shape[0] / height
            crop_to_view.append(np.array([[sx, 0, sx * x], [0, sy, sy * y], [0, 0, 1]]))
        projected = np.linalg.inv(crop_to_view[1]) @ affine @ crop_to_view[0]
        sh, sw = images[source].shape[:2]
        th, tw = images[target].shape[:2]
        mapped = self._project_corners((sh, sw), projected)
        if mapped is None:
            return None
        target_bounds = np.float32([[0, 0], [tw, 0], [tw, th], [0, th]])
        area, _ = cv2.intersectConvexConvex(mapped, target_bounds)
        return projected if area >= min(sw * sh, tw * th) * 0.02 else None

    def _match_translation(self, source, target):
        height, width = source.shape
        tile_w = max(24, width // 6)
        tile_h = max(24, height // 4)
        if tile_w > min(width, target.shape[1]) or tile_h > min(height, target.shape[0]):
            return None

        offsets = []
        for y in np.linspace(0, height - tile_h, 3, dtype=int):
            for x in np.linspace(0, width - tile_w, 6, dtype=int):
                tile = source[y:y + tile_h, x:x + tile_w]
                if tile.std() < 2:
                    continue
                scores = cv2.matchTemplate(target, tile, cv2.TM_CCOEFF_NORMED)
                _, score, _, (tx, ty) = cv2.minMaxLoc(scores)
                if score >= 0.86:
                    offsets.append((tx - x, ty - y))
        if len(offsets) < 3:
            return None

        votes = np.asarray(offsets)
        candidates = set()
        for vote in votes:
            agreeing = votes[np.max(np.abs(votes - vote), axis=1) <= 1]
            if len(agreeing) >= 3:
                candidates.add(tuple(np.rint(np.median(agreeing, axis=0)).astype(int)))

        verified = []
        for dx, dy in candidates:
            left, top = max(0, dx), max(0, dy)
            right, bottom = min(target.shape[1], dx + width), min(target.shape[0], dy + height)
            overlap_w, overlap_h = right - left, bottom - top
            if min(overlap_w, overlap_h) < 24 or overlap_w * overlap_h < min(source.size, target.size) * 0.2:
                continue
            a = target[top:bottom, left:right].astype(np.float32)
            b = source[top - dy:bottom - dy, left - dx:right - dx].astype(np.float32)
            # Remove broad gradients so a matching brightness ramp cannot establish alignment.
            fine_a = a - cv2.GaussianBlur(a, (0, 0), 3)
            fine_b = b - cv2.GaussianBlur(b, (0, 0), 3)
            correlation = cv2.matchTemplate(a, b, cv2.TM_CCOEFF_NORMED)[0, 0]
            detail = cv2.matchTemplate(fine_a, fine_b, cv2.TM_CCOEFF_NORMED)[0, 0]
            if correlation >= 0.94 and detail >= 0.5 and min(fine_a.std(), fine_b.std()) >= 1:
                verified.append((float(detail), dx, dy))

        if not verified:
            return None
        score, dx, dy = max(verified)
        if any(score - other_score < 0.06 and max(abs(dx - x), abs(dy - y)) > 3
               for other_score, x, y in verified):
            return None
        return np.array([[1, 0, dx], [0, 1, dy]], dtype=float)

    def _match_frames(self, matcher, source, target, source_shape, target_shape):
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
        similarity = None
        count = 0 if inliers is None else int(inliers.sum())
        if affine is not None and count >= max(8, len(matches) * 0.35):
            spread = np.ptp(src[inliers.ravel().astype(bool)], axis=0)
            if spread.max() >= 24 and spread.min() >= 6 and 0.5 <= np.hypot(*affine[:, 0]) <= 2:
                similarity = np.vstack((affine, [0, 0, 1]))
                if count >= len(matches) * 0.8:
                    return similarity

        perspective, inliers = cv2.findHomography(src, dst, cv2.USAC_MAGSAC, 3)
        if perspective is None or inliers.sum() < max(10, len(matches) * 0.35, count + 3):
            return similarity
        accepted = inliers.ravel().astype(bool)
        if any(cv2.contourArea(cv2.convexHull(points[accepted])) < np.prod(shape) * 0.01
               for points, shape in ((src, source_shape), (dst, target_shape))):
            return similarity
        projected = self._project_corners(source_shape, perspective)
        if projected is None:
            return similarity
        height, width = target_shape
        target_bounds = np.float32([[0, 0], [width, 0], [width, height], [0, height]])
        overlap, _ = cv2.intersectConvexConvex(projected, target_bounds)
        return perspective if overlap >= min(np.prod(source_shape), width * height) * 0.08 else similarity

    def _project_corners(self, shape, transform):
        height, width = shape
        corners = np.float32([[0, 0], [width, 0], [width, height], [0, height]])
        depth = corners @ transform[2, :2] + transform[2, 2]
        if not np.isfinite(depth).all() or depth.min() * depth.max() <= 0:
            return None
        projected = cv2.perspectiveTransform(corners[None], transform)[0]
        if not np.isfinite(projected).all() or not cv2.isContourConvex(projected):
            return None
        if not 0.2 <= cv2.contourArea(projected, oriented=True) / (width * height) <= 5:
            return None
        return projected

    def _compose(self, images, transforms):
        bounds = []
        for index, image in enumerate(images):
            height, width = image.shape[:2]
            projected = self._project_corners((height, width), transforms[index])
            if projected is None:
                raise ValueError("Unstable frame projection")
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
            to_region = np.array([[1, 0, -start[0]], [0, 1, -start[1]], [0, 0, 1]])
            transform = to_region @ transforms[index]
            rows, cols = image.shape[:2]
            # Feather only the edges and keep positive weights on the full footprint.
            dx = np.minimum(np.arange(cols) + 1, cols - np.arange(cols))
            dy = np.minimum(np.arange(rows) + 1, rows - np.arange(rows))
            weight = np.minimum(np.minimum(dx[None, :], dy[:, None]), 48).astype(np.float32) / 48
            region = np.s_[y:y+h, x:x+w]
            weights[region] += cv2.warpPerspective(weight, transform, (w, h))
            pixels[region] += cv2.warpPerspective(image * weight[:, :, None], transform, (w, h))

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
            self.capture_areas.clear()

    def get_count(self):
        with self.lock:
            return len(self.images)
