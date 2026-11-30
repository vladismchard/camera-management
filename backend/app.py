# backend/app.py
from flask import Flask, Response, jsonify, send_file, request
from flask_cors import CORS
from camera import Camera, crop_frame
from focus_detector import FocusDetector
from image_stitcher import ImageStitcher
from autofocus import AutoFocus
import logging
import threading
import time
import cv2
import os
import json
import math
import numpy as np

auto_focus_mode = False
zoom_area = None  # Format: {'x': int, 'y': int, 'w': int, 'h': int} or None
focus_lock = threading.Lock()
autofocus_status = {'running': False, 'total_steps': 0, 'delay': AutoFocus.CAPTURE_DELAY, 'started_at': None}

logging.basicConfig(level=logging.INFO)
logger = logging.getLogger(__name__)

class NumpyEncoder(json.JSONEncoder):
    def default(self, obj):
        if isinstance(obj, np.integer):
            return int(obj)
        if isinstance(obj, np.floating):
            return float(obj)
        if isinstance(obj, np.bool_):
            return bool(obj)
        if isinstance(obj, np.ndarray):
            return obj.tolist()
        return super().default(obj)

app = Flask(__name__)
app.json_encoder = NumpyEncoder
CORS(app)

try:
    camera = Camera()
    detector = FocusDetector(sensitivity=0.0)
    stitcher = ImageStitcher()
    autofocus = AutoFocus(camera, detector)
    logger.info("All components initialized successfully")
except Exception as e:
    logger.error(f"Failed to initialize: {e}")
    camera = None
    detector = None
    stitcher = None
    autofocus = None


def sample_focus():
    while True:
        try:
            with focus_lock:
                frame = camera.capture_single()
                if frame is None:
                    detector.clear_history()
                else:
                    detector.check_focus(crop_frame(frame, zoom_area))
        except cv2.error:
            logger.exception("Could not sample camera focus")
        time.sleep(0.35)


if camera is not None and detector is not None:
    threading.Thread(target=sample_focus, daemon=True, name='focus-sampler').start()


def _annotate_frame(frame, focus_info):
    """Добавляет аннотации фокуса на кадр"""
    annotated = frame.copy()
    h, w = annotated.shape[:2]
    
    # Определяем цвет и текст статуса
    is_focused = focus_info['is_focused']
    color = (0, 255, 0) if is_focused else (0, 0, 255)  # BGR: зелёный/красный
    status_text = "FOCUSED" if is_focused else "BLURRED"
    
    # Рисуем полупрозрачный фон для текста
    overlay = annotated.copy()
    cv2.rectangle(overlay, (10, 10), (300, 100), (0, 0, 0), -1)
    cv2.addWeighted(overlay, 0.6, annotated, 0.4, 0, annotated)
    
    # Добавляем текст статуса
    cv2.putText(annotated, status_text, (20, 50), 
                cv2.FONT_HERSHEY_SIMPLEX, 1.2, color, 3)
    
    # Добавляем метрики
    variance_text = f"Variance: {focus_info['variance']:.2f}"
    threshold = focus_info["adaptive_threshold"]
    threshold_text = "Calibrating" if threshold is None else f"Threshold: {threshold:.2f}"
    
    cv2.putText(annotated, variance_text, (20, 80), 
                cv2.FONT_HERSHEY_SIMPLEX, 0.5, (255, 255, 255), 1)
    cv2.putText(annotated, threshold_text, (20, 95), 
                cv2.FONT_HERSHEY_SIMPLEX, 0.5, (255, 255, 255), 1)
    
    return annotated


def generate_frames():
    """Generate video frames with optional focus detection overlay"""
    if camera is None:
        logger.error("Camera not available for streaming")
        return
    
    try:
        for frame in camera.capture_stream():
            if frame is None:
                continue
            with focus_lock:
                frame = crop_frame(frame, zoom_area)
                focus_info = detector.last_check if auto_focus_mode else None
            annotated_frame = _annotate_frame(frame, focus_info) if focus_info else frame
            
            ret, buffer = cv2.imencode('.jpg', annotated_frame)
            if ret:
                frame_bytes = buffer.tobytes()
                yield (b'--frame\r\n'
                       b'Content-Type: image/jpeg\r\n\r\n' + frame_bytes + b'\r\n')
    except Exception as e:
        logger.error(f"Error in frame generation: {e}", exc_info=True)

@app.route('/stream')
def stream():
    if camera is None or camera.frame_dimensions() is None:
        return jsonify({'error': 'Камера недоступна'}), 503
    response = Response(
        generate_frames(),
        mimetype='multipart/x-mixed-replace; boundary=frame'
    )
    response.headers['Cache-Control'] = 'no-store, no-cache, must-revalidate, max-age=0'
    response.headers['Pragma'] = 'no-cache'
    return response


@app.route('/metrics')
def metrics():
    if detector is None:
        return jsonify({'error': 'Детектор недоступен'}), 503
    with focus_lock:
        return jsonify(detector.get_metrics())


@app.route('/set_zoom', methods=['POST'])
def set_zoom():
    """Установить область приближения (zoom)"""
    global zoom_area
    data = request.get_json(silent=True)
    keys = ('x', 'y', 'w', 'h')
    if not isinstance(data, dict) or any(type(data.get(key)) is not int for key in keys):
        return jsonify({'error': 'Необходимы целые параметры x, y, w, h'}), 400

    x, y, w, h = (data[key] for key in keys)
    if min(x, y) < 0 or min(w, h) <= 0:
        return jsonify({'error': 'Некорректные координаты или размеры области'}), 400

    dimensions = camera.frame_dimensions() if camera is not None else None
    if dimensions is None:
        return jsonify({'error': 'Камера недоступна'}), 503

    width, height = dimensions
    if x + w > width or y + h > height:
        return jsonify({'error': 'Область приближения выходит за границы кадра'}), 400

    area = None if (x, y, w, h) == (0, 0, width, height) else dict(zip(keys, (x, y, w, h)))
    with focus_lock:
        if area != zoom_area:
            zoom_area = area
            detector.clear_history()
    return jsonify({'status': 'success', 'zoom_area': area})




@app.route('/capture', methods=['POST'])
def capture():
    logger.info("Capture endpoint called")
    if camera is None:
        return jsonify({'error': 'Камера недоступна'}), 503

    try:
        frame = camera.capture_single()
        if frame is None:
            return jsonify({'error': 'Не удалось захватить кадр'}), 500

        with focus_lock:
            height, width = frame.shape[:2]
            full_frame = frame
            area = zoom_area
            frame = crop_frame(frame, area)
            focus_info = detector.check_focus(frame, sample=False)
        x, y = (area['x'], area['y']) if area and area['x'] < width and area['y'] < height else (0, 0)

        if not focus_info['is_focused']:
            logger.info(f"Frame skipped — not focused, variance={focus_info['variance']:.2f}")
            return jsonify({
                'status': 'skipped',
                'reason': 'calibrating' if focus_info['calibrating'] else 'not_focused',
                'variance': float(focus_info['variance']),
                'threshold': focus_info['adaptive_threshold'],
                'count': stitcher.get_count()
            })

        reference_width = min(width, 640)
        reference_height = max(1, round(height * reference_width / width))
        reference = cv2.cvtColor(cv2.resize(full_frame, (reference_width, reference_height), interpolation=cv2.INTER_AREA),
                                 cv2.COLOR_BGR2GRAY)
        frame_id = stitcher.add_image(frame, capture_area=(width, height, x, y), scene_reference=reference)
        count = stitcher.get_count()
        logger.info(f"Frame added, count={count}, variance={focus_info['variance']:.2f}")

        return jsonify({
            'status': 'success',
            'count': count,
            'frame_id': frame_id,
            'threshold': focus_info['adaptive_threshold'],
            'variance': float(focus_info['variance'])
        })

    except Exception as e:
        logger.error(f"Error in capture: {e}", exc_info=True)
        return jsonify({'error': str(e)}), 500


@app.route('/autofocus', methods=['POST'])
def run_autofocus():
    logger.info("Autofocus endpoint called")
    if autofocus is None:
        return jsonify({'error': 'Автофокус недоступен'}), 503

    if autofocus_status['running']:
        return jsonify({'error': 'Автофокус уже выполняется'}), 409

    try:
        data = request.get_json() or {}
        num_steps = int(data.get('num_steps', 3))
        step_size = int(data.get('step_size', 1))

        autofocus_status['running'] = True
        autofocus_status['total_steps'] = num_steps
        autofocus_status['started_at'] = time.time()
        autofocus_status['delay'] = AutoFocus.CAPTURE_DELAY

        autofocus.clear()
        series_area = zoom_area

        def worker():
            try:
                autofocus.capture_series(num_steps, step_size, zoom_area=series_area)
            except Exception as e:
                logger.error(f"Error in autofocus worker: {e}", exc_info=True)
            finally:
                autofocus_status['running'] = False

        threading.Thread(target=worker, daemon=True).start()

        return jsonify({
            'status': 'started',
            'total_steps': int(num_steps),
            'delay': int(autofocus_status['delay'])
        })

    except Exception as e:
        logger.error(f"Error starting autofocus: {e}", exc_info=True)
        autofocus_status['running'] = False
        return jsonify({'error': str(e)}), 500


@app.route('/autofocus/progress')
def autofocus_progress():
    if autofocus is None:
        return jsonify({'error': 'Автофокус недоступен'}), 503

    results = autofocus.get_results()
    best = autofocus.get_best_result()

    return jsonify({
        'status': 'success',
        'running': bool(autofocus_status['running']),
        'results': results,
        'best': best,
        'total_steps': int(len(results)),
        'expected_steps': int(autofocus_status['total_steps']),
        'delay': int(autofocus_status['delay']),
        'started_at': autofocus_status['started_at']
    })


@app.route('/autofocus/frame/<int:step>')
def get_autofocus_frame(step):
    if autofocus is None:
        return jsonify({'error': 'Автофокус недоступен'}), 503

    frame = autofocus.get_frame_by_step(step)
    if frame is None:
        return jsonify({'error': f'Нет кадра для шага {step}'}), 404

    _, buffer = camera.encode_frame(frame)
    response = Response(buffer.tobytes(), mimetype='image/jpeg')
    response.headers['Cache-Control'] = 'no-store, no-cache, must-revalidate, max-age=0'
    response.headers['Pragma'] = 'no-cache'
    return response


@app.route('/autofocus/best-frame')
def get_best_frame():
    if autofocus is None:
        return jsonify({'error': 'Автофокус недоступен'}), 503

    frame = autofocus.get_best_frame()
    if frame is None:
        return jsonify({'error': 'Нет результатов автофокуса'}), 404

    _, buffer = camera.encode_frame(frame)
    response = Response(buffer.tobytes(), mimetype='image/jpeg')
    response.headers['Cache-Control'] = 'no-store, no-cache, must-revalidate, max-age=0'
    response.headers['Pragma'] = 'no-cache'
    return response


@app.route('/stitch', methods=['POST'])
def stitch():
    if stitcher is None:
        return jsonify({'error': 'Склейка недоступна'}), 503
    data = request.get_json(silent=True) if request.is_json else {}
    if not isinstance(data, dict):
        return jsonify({'error': 'Некорректный запрос склейки'}), 400
    frame_ids = data.get('frame_ids', stitcher.get_ids())
    if (not isinstance(frame_ids, list)
            or any(not isinstance(frame_id, str) for frame_id in frame_ids)
            or len(set(frame_ids)) != len(frame_ids)):
        return jsonify({'error': 'Выберите уникальные кадры для склейки'}), 400
    count = len(frame_ids)
    if count < 2:
        return jsonify({'error': f'Нужно минимум 2 изображения, сейчас {count}'}), 400

    try:
        stitched, result = stitcher.stitch(frame_ids=frame_ids)
    except KeyError:
        return jsonify({'error': 'Один из выбранных кадров уже удалён'}), 409
    except OSError as error:
        return jsonify({'error': str(error)}), 500

    if stitched is not None:
        return jsonify({
            'status': 'success',
            'filepath': result,
            'filename': os.path.basename(result),
            'count': count,
            'method': 'auto'
        })
    return jsonify({'error': result}), 422


@app.get('/frames')
def list_frames():
    if stitcher is None:
        return jsonify({'error': 'Подборка недоступна'}), 503
    return jsonify({'frame_ids': stitcher.get_ids()})


@app.get('/frames/<frame_id>')
def get_frame(frame_id):
    frame = stitcher.get_image(frame_id) if stitcher is not None else None
    if frame is None:
        return jsonify({'error': 'Кадр не найден'}), 404
    if request.args.get('thumbnail') == '1':
        height, width = frame.shape[:2]
        if width > 320:
            frame = cv2.resize(frame, (320, max(1, round(height * 320 / width))))
    ok, buffer = cv2.imencode('.jpg', frame)
    if not ok:
        return jsonify({'error': 'Не удалось открыть кадр'}), 500
    return Response(buffer.tobytes(), mimetype='image/jpeg')


@app.delete('/frames/<frame_id>')
def delete_frame(frame_id):
    if stitcher is None or not stitcher.remove_image(frame_id):
        return jsonify({'error': 'Кадр не найден'}), 404
    return jsonify({'status': 'success'})


@app.route('/clear', methods=['POST'])
def clear():
    stitcher.clear()
    return jsonify({'status': 'success', 'count': 0})


@app.route('/count')
def count():
    return jsonify({'count': stitcher.get_count()})


@app.route('/stitched/<filename>')
def get_stitched(filename):
    if stitcher is None or filename != os.path.basename(filename):
        return jsonify({'error': 'Файл не найден'}), 404
    filepath = os.path.abspath(os.path.join(stitcher.output_dir, filename))
    if os.path.isfile(filepath):
        return send_file(filepath, mimetype='image/jpeg', as_attachment=request.args.get('download') == '1')
    return jsonify({'error': 'Файл не найден'}), 404


@app.route('/health')
def health():
    dimensions = camera.frame_dimensions() if camera is not None else None
    if dimensions is None:
        return jsonify({'status': 'error', 'camera': False}), 503

    img_w, img_h = dimensions

    return jsonify({
        'status': 'ok',
        'camera': True,
        'detector': detector is not None,
        'stitcher': stitcher is not None,
        'autofocus': autofocus is not None,
        'image_count': stitcher.get_count() if stitcher else 0,
        'dimensions': {'width': img_w, 'height': img_h},
        'zoom_area': zoom_area
    })

@app.route('/focus/mode', methods=['GET'])
def get_focus_mode():
    """Получить текущий режим проверки фокуса"""
    return jsonify({
        'status': 'success',
        'auto_mode': auto_focus_mode
    })

@app.route('/focus/mode', methods=['POST'])
def set_focus_mode():
    """Установить режим проверки фокуса"""
    global auto_focus_mode
    try:
        data = request.get_json()
        auto_focus_mode = data.get('auto_mode', False)
        
        logger.info(f"Focus mode changed to: {'AUTO' if auto_focus_mode else 'MANUAL'}")
        return jsonify({
            'status': 'success',
            'auto_mode': auto_focus_mode
        })
    except Exception as e:
        logger.error(f"Error setting focus mode: {e}")
        return jsonify({'error': str(e)}), 500


@app.route('/focus/check', methods=['POST'])
def check_focus_manual():
    """Ручная проверка фокуса без обновления истории стрима"""
    if camera is None:
        return jsonify({'error': 'Камера недоступна'}), 503
    
    try:
        frame = camera.capture_single()
        if frame is None:
            return jsonify({'error': 'Не удалось захватить кадр'}), 500
        
        with focus_lock:
            frame = crop_frame(frame, zoom_area)
            focus_info = detector.check_focus(frame, sample=False)
        
        return jsonify({
            'status': 'success',
            'is_focused': bool(focus_info['is_focused']),
            'variance': float(focus_info['variance']),
            'adaptive_threshold': focus_info['adaptive_threshold'],
            'calibrating': focus_info['calibrating']
        })
    except Exception as e:
        logger.error(f"Error in check_focus_manual: {e}", exc_info=True)
        return jsonify({'error': str(e)}), 500
@app.route('/focus/threshold', methods=['GET'])
def get_threshold():
    """Получить текущие настройки порога"""
    if detector is None:
        return jsonify({'error': 'Детектор недоступен'}), 503
    
    config = detector.get_threshold_config()
    return jsonify({
        'status': 'success',
        **config
    })

@app.route('/focus/threshold', methods=['POST'])
def set_threshold():
    """Установить новые настройки порога"""
    if detector is None:
        return jsonify({'error': 'Детектор недоступен'}), 503
    
    data = request.get_json(silent=True)
    if not isinstance(data, dict):
        return jsonify({'error': 'Некорректные настройки порога'}), 400
    auto = data.get('auto_threshold')
    if 'auto_threshold' in data and type(auto) is not bool:
        return jsonify({'error': 'Некорректный режим порога'}), 400
    with focus_lock:
        try:
            base = float(data.get('base_threshold', detector.base_threshold))
        except (TypeError, ValueError, OverflowError):
            return jsonify({'error': 'Введите числовой порог'}), 400
        if not math.isfinite(base) or base < 0:
            return jsonify({'error': 'Порог должен быть конечным числом от 0'}), 400
        detector.set_threshold(base, None if auto is None else float(auto))
        return jsonify({'status': 'success', **detector.get_threshold_config()})


if __name__ == '__main__':
    app.run(host='0.0.0.0', port=5000)
