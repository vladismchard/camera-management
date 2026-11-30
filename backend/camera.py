# backend/camera.py
import cv2
import os
import re
import threading
import time
import logging

logger = logging.getLogger(__name__)

def crop_frame(frame, area):
    if area is None:
        return frame

    height, width = frame.shape[:2]
    x, y, w, h = (area[key] for key in ('x', 'y', 'w', 'h'))
    if x >= width or y >= height:
        return frame
    return frame[y:y + h, x:x + w]


class Camera:
    FRAME_TIMEOUT = 2.0

    def __init__(self):
        self.cap = None
        self.device = self._parse_device(os.getenv('CAMERA_DEVICE', '0'))
        
        # Переменные для фонового потока
        self.current_frame = None
        self.last_frame_at = 0.0
        self.is_running = True
        self.lock = threading.Lock()
        
        # Запускаем фоновое чтение кадров
        self.thread = threading.Thread(target=self._update_frame, daemon=True)
        self.thread.start()
        
        # Ждем, пока появится первый кадр
        time.sleep(1.0)
    
    def _parse_device(self, device_str):
        if device_str.startswith('/dev/video'):
            match = re.search(r'\d+$', device_str)
            return int(match.group()) if match else 0
        return int(device_str)
    
    def _init_camera(self):
        try:
            self.cap = cv2.VideoCapture(self.device)
            if not self.cap.isOpened():
                logger.error(f"Cannot open camera device {self.device}")
                self.cap.release()
                self.cap = None
            else:
                self.cap.set(cv2.CAP_PROP_FRAME_WIDTH, 1280)
                self.cap.set(cv2.CAP_PROP_FRAME_HEIGHT, 720)
        except Exception as e:
            logger.error(f"Error initializing camera: {e}")
            self.cap = None
    
    def _update_frame(self):
        """Фоновый поток, который постоянно вычитывает камеру, опустошая буфер"""
        while self.is_running:
            if self.cap is None:
                self._init_camera()
                if self.cap is None:
                    time.sleep(1)
                    continue

            try:
                success, frame = self.cap.read()
            except cv2.error as error:
                logger.warning("Camera read failed: %s", error)
                success, frame = False, None
            if success:
                with self.lock:
                    self.current_frame = frame
                    self.last_frame_at = time.monotonic()
            elif time.monotonic() - self.last_frame_at > self.FRAME_TIMEOUT:
                self.cap.release()
                self.cap = None
                time.sleep(1)
            time.sleep(0.01) 

    def frame_dimensions(self):
        with self.lock:
            if self._has_fresh_frame():
                height, width = self.current_frame.shape[:2]
                return width, height
        return None

    def _has_fresh_frame(self):
        return (
            self.current_frame is not None
            and time.monotonic() - self.last_frame_at <= self.FRAME_TIMEOUT
        )
    
    def capture_stream(self):
        """Возвращает кадры для видеотрансляции на сайте"""
        while True:
            frame = self.capture_single()
            
            if frame is not None:
                yield frame
            
            time.sleep(0.05) # ~20 FPS для потока
    
    def capture_single(self):
        """Возвращает самый свежий кадр мгновенно"""
        with self.lock:
            if self._has_fresh_frame():
                return self.current_frame.copy()
        return None
    
    def encode_frame(self, frame, quality=85):
        return cv2.imencode('.jpg', frame, [cv2.IMWRITE_JPEG_QUALITY, quality])
    
    def __del__(self):
        self.is_running = False
        if hasattr(self, 'thread'):
            self.thread.join(timeout=1.0)
        if self.cap is not None:
            self.cap.release()
