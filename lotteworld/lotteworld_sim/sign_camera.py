"""안내판별 최근 영상 프레임에 YOLOX-Nano 사람 감지 박스를 표시한다."""

import json
from math import isfinite
from pathlib import Path
from threading import Event, Lock, Thread
from time import monotonic
from urllib.parse import urlsplit


CONNECTING = "안내판 영상을 연결하는 중입니다"
UNAVAILABLE = "영상 입력을 읽을 수 없습니다. 연결을 다시 시도합니다"
FRAME_INTERVAL = 1 / 8
MAX_FRAME_AGE = 3
IDLE_TIMEOUT = 5


def load_sign_cameras(config_path, sign_ids):
    if config_path is None:
        return {}
    config_path = Path(config_path).resolve()
    try:
        config = json.loads(config_path.read_text(encoding="utf-8-sig"))
    except OSError as error:
        raise ValueError(f"안내판 영상 설정 파일을 읽을 수 없습니다. ({config_path})") from error
    except (json.JSONDecodeError, UnicodeError) as error:
        raise ValueError("안내판 영상 설정은 올바른 UTF-8 JSON이어야 합니다.") from error
    if not isinstance(config, dict) or not isinstance(config.get("sources"), dict):
        raise ValueError("안내판 영상 설정에는 sources 객체가 필요합니다.")
    model = config.get("model")
    if not isinstance(model, str) or not model.strip():
        raise ValueError("안내판 영상 설정에 YOLOX-Nano 모델 경로가 필요합니다.")
    model_path = config_path.parent / model
    cameras = {}
    for sign_id, source in config["sources"].items():
        if sign_id not in sign_ids:
            raise ValueError(f"영상 입력에 등록되지 않은 안내판 ID가 있습니다. ({sign_id})")
        if type(source) is int and source >= 0:
            cameras[sign_id] = SignCamera(source, model_path)
            continue
        if not isinstance(source, str) or not source.strip():
            raise ValueError(f"영상 입력은 파일 경로, 웹캠 번호 또는 HTTP(S) 주소여야 합니다. ({sign_id})")
        try:
            url = urlsplit(source) if "://" in source else None
        except ValueError as error:
            raise ValueError(f"안내판 영상 입력 주소가 올바르지 않습니다. ({sign_id})") from error
        if url and (url.scheme not in {"http", "https"} or not url.hostname):
            raise ValueError(f"영상 입력 주소는 HTTP(S)를 사용해야 합니다. ({sign_id})")
        cameras[sign_id] = SignCamera(source if url else str(config_path.parent / source), model_path,
                                      is_file=url is None)
    return cameras


class PersonDetector:
    """공개 YOLOX-Nano ONNX 모델의 COCO person 출력만 사용한다."""

    SIZE = 416
    CONFIDENCE = 0.3

    def __init__(self, cv2, np, model_path):
        self.cv2 = cv2
        self.np = np
        self.net = cv2.dnn.readNetFromONNX(np.frombuffer(model_path.read_bytes(), dtype=np.uint8))
        grids = []
        strides = []
        for stride in (8, 16, 32):
            cells = self.SIZE // stride
            y, x = np.indices((cells, cells))
            grids.append(np.stack((x, y), axis=-1).reshape(-1, 2))
            strides.append(np.full(cells * cells, stride))
        self.grid = np.concatenate(grids).astype(np.float32)
        self.stride = np.concatenate(strides).astype(np.float32)[:, None]

    def draw_boxes(self, frame):
        cv2, np = self.cv2, self.np
        height, width = frame.shape[:2]
        scale = self.SIZE / max(height, width)
        size = max(1, int(width * scale)), max(1, int(height * scale))
        padded = np.full((self.SIZE, self.SIZE, 3), 114, dtype=np.uint8)
        padded[:size[1], :size[0]] = cv2.resize(frame, size)
        self.net.setInput(cv2.dnn.blobFromImage(padded))
        predictions = self.net.forward()[0]
        if predictions.shape != (len(self.grid), 85):
            raise ValueError("YOLOX-Nano COCO 모델의 출력 형식이 일치하지 않습니다.")
        scores = predictions[:, 4] * predictions[:, 5]  # COCO 클래스 0은 person이다.
        keep = np.isfinite(scores) & (scores >= self.CONFIDENCE) & (predictions[:, 5:].argmax(axis=1) == 0)
        centers = (predictions[keep, :2] + self.grid[keep]) * self.stride[keep]
        half_sizes = np.exp(np.clip(predictions[keep, 2:4], -16, 16)) * self.stride[keep] / 2
        corners = np.concatenate((centers - half_sizes, centers + half_sizes), axis=1) / scale
        corners = np.clip(corners, 0, [width - 1, height - 1, width - 1, height - 1])
        valid = np.isfinite(corners).all(axis=1) & (corners[:, 2:] > corners[:, :2]).all(axis=1)
        corners = np.rint(corners[valid]).astype(int)
        scores = scores[keep][valid]
        rectangles = np.column_stack((corners[:, :2], corners[:, 2:] - corners[:, :2])).tolist()
        picked = cv2.dnn.NMSBoxes(rectangles, scores.tolist(), self.CONFIDENCE, 0.45)
        for index in np.asarray(picked).reshape(-1):
            x1, y1, x2, y2 = corners[index].tolist()
            cv2.rectangle(frame, (x1, y1), (x2, y2), (64, 255, 75), max(2, width // 320))


class SignCamera:
    def __init__(self, source, model_path, *, is_file=False):
        self.source = source
        self.model_path = model_path
        self.is_file = is_file
        self.lock = Lock()
        self.closed = Event()
        self.worker = None
        self.last_request = 0.0
        self.retry_at = 0.0
        self.frame = None
        self.message = CONNECTING

    def snapshot(self):
        with self.lock:
            self.last_request = monotonic()
            if self.worker is None and self.last_request >= self.retry_at and not self.closed.is_set():
                self.worker = Thread(target=self._run, name="sign-camera", daemon=True)
                self.worker.start()
            if self.frame and self.last_request - self.frame[0] <= MAX_FRAME_AGE:
                return self.frame[1], None
            return None, UNAVAILABLE if self.frame else self.message

    def close(self):
        with self.lock:
            self.closed.set()

    def _active(self):
        with self.lock:
            return not self.closed.is_set() and monotonic() - self.last_request < IDLE_TIMEOUT

    def _set_message(self, message):
        with self.lock:
            self.message = message
            self.frame = None

    def _run(self):
        try:
            try:
                import cv2
                import numpy as np
            except ImportError:
                self._set_message("영상 분석을 사용하려면 OpenCV를 설치해야 합니다")
                return
            try:
                detector = PersonDetector(cv2, np, self.model_path)
            except (OSError, cv2.error):
                self._set_message("YOLOX-Nano 모델을 불러올 수 없습니다. 설정을 확인하세요")
                return
            while self._active():
                try:
                    self._read_frames(cv2, detector)
                except ValueError as error:
                    self._set_message(str(error))
                    return
                except (cv2.error, OSError):
                    pass
                if not self._active():
                    self._set_message(CONNECTING)
                    break
                self._set_message(UNAVAILABLE)
                self.closed.wait(1)
        finally:
            with self.lock:
                self.frame = None
                self.worker = None
                self.retry_at = monotonic() + 1

    def _read_frames(self, cv2, detector):
        if self.is_file or isinstance(self.source, int):
            capture = cv2.VideoCapture(self.source)
        else:
            capture = cv2.VideoCapture(self.source, cv2.CAP_FFMPEG, [
                cv2.CAP_PROP_OPEN_TIMEOUT_MSEC, 2500, cv2.CAP_PROP_READ_TIMEOUT_MSEC, 2500,
            ])

        try:
            if not capture.isOpened():
                return
            fps = capture.get(cv2.CAP_PROP_FPS) if self.is_file else 0
            period = 1 / fps if isfinite(fps) and fps > 0 else 1 / 24
            next_playback = monotonic()
            next_sample = next_playback
            has_frames = False
            while self._active():
                ok, frame = capture.read()
                if not ok:
                    if self.is_file and has_frames and capture.set(cv2.CAP_PROP_POS_FRAMES, 0):
                        has_frames = False
                        continue
                    return
                has_frames = True
                captured = monotonic()
                if captured >= next_sample:
                    next_sample += FRAME_INTERVAL
                    if next_sample <= captured:
                        next_sample = captured + FRAME_INTERVAL
                    detector.draw_boxes(frame)
                    encoded, jpeg = cv2.imencode(".jpg", frame, [cv2.IMWRITE_JPEG_QUALITY, 85])
                    if encoded:
                        with self.lock:
                            self.frame = captured, jpeg.tobytes()
                if self.is_file:
                    next_playback += period
                    self.closed.wait(max(0, next_playback - monotonic()))
        finally:
            capture.release()
