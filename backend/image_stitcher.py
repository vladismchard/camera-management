# backend/image_stitcher.py
import cv2
import logging
from datetime import datetime
import os
from threading import Lock
from uuid import uuid4

logger = logging.getLogger(__name__)

class ImageStitcher:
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

        # SCANS models a camera moving along a flat surface. PANORAMA can
        # handle perspective changes when the camera is tilted between shots.
        for mode in (cv2.Stitcher_SCANS, cv2.Stitcher_PANORAMA):
            try:
                status, stitched = cv2.Stitcher_create(mode).stitch(images)
            except cv2.error:
                logger.exception("Automatic stitching failed in mode %s", mode)
                continue
            if status == cv2.Stitcher_OK:
                try:
                    return stitched, self._save_image(stitched, 'auto')
                except (OSError, cv2.error):
                    logger.exception("Could not save stitched JPEG")
                    raise OSError("Не удалось сохранить результат склейки")
            logger.info("Automatic stitching mode %s returned %s", mode, status)

        return None, "Не удалось совместить кадры. Оставьте примерно половину предыдущего кадра в следующем снимке."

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
