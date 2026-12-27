from __future__ import annotations

import logging
import os
import threading
import time
from dataclasses import dataclass
from datetime import datetime
from pathlib import Path
from typing import Any
from uuid import uuid4

import cv2
import numpy as np

from .alert_policy import VehicleAlertPolicy
from .motion_compensation import CameraMotionCompensator
from .object_classes import DETECTION_CLASSES, VEHICLE_CLASSES
from .config import AppConfig, ModelConfig, VideoConfig
from .models import BoundingBox, DetectionPayload, now_iso
from .tracking import IoUTracker, TrackedObject, TrackingDetection, bbox_iou

LOGGER = logging.getLogger(__name__)
CUDA_PROVIDER = "CUDAExecutionProvider"
CPU_PROVIDER = "CPUExecutionProvider"
TENSORRT_PROVIDER = "TensorrtExecutionProvider"

# yolo11n.onnx deployed on the robot is a COCO-80 detection model.  Keep this
# table separate from the configured *business* target classes: aliases such
# as "自行车" must never shift the model-output class indexes.
COCO80_CLASS_NAMES = (
    "person", "bicycle", "car", "motorcycle", "airplane", "bus", "train", "truck", "boat",
    "traffic light", "fire hydrant", "stop sign", "parking meter", "bench", "bird", "cat", "dog",
    "horse", "sheep", "cow", "elephant", "bear", "zebra", "giraffe", "backpack", "umbrella",
    "handbag", "tie", "suitcase", "frisbee", "skis", "snowboard", "sports ball", "kite",
    "baseball bat", "baseball glove", "skateboard", "surfboard", "tennis racket", "bottle", "wine glass",
    "cup", "fork", "knife", "spoon", "bowl", "banana", "apple", "sandwich", "orange", "broccoli",
    "carrot", "hot dog", "pizza", "donut", "cake", "chair", "couch", "potted plant", "bed",
    "dining table", "toilet", "tv", "laptop", "mouse", "remote", "keyboard", "cell phone",
    "microwave", "oven", "toaster", "sink", "refrigerator", "book", "clock", "vase", "scissors",
    "teddy bear", "hair drier", "toothbrush",
)
VEHICLE_ALERT_CLASSES = VEHICLE_CLASSES


def _gstreamer_escape(value: str) -> str:
    return value.replace("\\", "\\\\").replace('"', '\\"')


def build_gstreamer_rtsp_pipeline(config: VideoConfig) -> str:
    codec = str(config.rtsp_codec).strip().lower()
    if codec not in {"h264", "h265", "hevc"}:
        raise ValueError(f"unsupported RTSP codec for hardware decoding: {config.rtsp_codec}")
    is_h265 = codec in {"h265", "hevc"}
    depay = "rtph265depay" if is_h265 else "rtph264depay"
    parser = "h265parse" if is_h265 else "h264parse"
    transport = "tcp" if str(config.rtsp_transport).lower() == "tcp" else "udp"
    drop_interval = min(30, max(0, int(config.hardware_decode_drop_frame_interval)))
    return (
        f'rtspsrc location="{_gstreamer_escape(str(config.source))}" '
        f"protocols={transport} latency={max(0, int(config.rtsp_latency_ms))} drop-on-latency=true ! "
        f"{depay} ! {parser} ! nvv4l2decoder enable-max-performance=true "
        f"drop-frame-interval={drop_interval} ! nvvidconv ! "
        f"video/x-raw,format=BGRx,width={int(config.width)},height={int(config.height)} ! "
        "videoconvert ! video/x-raw,format=BGR ! "
        "appsink drop=true max-buffers=1 sync=false"
    )


def letterbox(frame, image_size: int) -> tuple[Any, float, int, int]:
    height, width = frame.shape[:2]
    scale = min(image_size / width, image_size / height)
    resized_width = int(round(width * scale))
    resized_height = int(round(height * scale))
    resized = cv2.resize(frame, (resized_width, resized_height), interpolation=cv2.INTER_LINEAR)

    pad_x = (image_size - resized_width) // 2
    pad_y = (image_size - resized_height) // 2
    right = image_size - resized_width - pad_x
    bottom = image_size - resized_height - pad_y
    padded = cv2.copyMakeBorder(
        resized,
        pad_y,
        bottom,
        pad_x,
        right,
        cv2.BORDER_CONSTANT,
        value=(114, 114, 114),
    )
    return padded, scale, pad_x, pad_y


@dataclass
class InferenceTiming:
    preprocess_seconds: float = 0.0
    session_run_seconds: float = 0.0
    parse_seconds: float = 0.0
    providers: str = ""


def _nms_keep_indices(keep) -> list[int]:
    if keep is None or len(keep) == 0:
        return []
    indices: list[int] = []
    for item in keep:
        if isinstance(item, (list, tuple)):
            item = item[0]
        elif hasattr(item, "item"):
            item = item.item()
        indices.append(int(item))
    return indices


def parse_yolo_predictions(
    predictions,
    *,
    frame_h: int,
    frame_w: int,
    scale: float,
    pad_x: int,
    pad_y: int,
    confidence: float,
    nms_iou_threshold: float,
    class_names: list[str],
) -> list[RawDetection]:
    array = np.asarray(predictions, dtype=np.float32)
    while array.ndim > 2 and array.shape[0] == 1:
        array = array.reshape(array.shape[1:])
    if array.ndim != 2:
        return []
    row_looks_like_features = 5 <= array.shape[0] <= 256
    col_looks_like_features = 5 <= array.shape[1] <= 256
    if row_looks_like_features and not col_looks_like_features:
        array = array.T
    elif row_looks_like_features and col_looks_like_features and array.shape[0] < array.shape[1]:
        array = array.T
    if array.shape[1] < 5:
        return []

    xywh = array[:, :4]
    class_scores = array[:, 4:]
    if class_scores.shape[1] <= 1:
        class_ids = np.zeros(array.shape[0], dtype=np.int32)
        scores = class_scores[:, 0] if class_scores.shape[1] == 1 else np.zeros(array.shape[0], dtype=np.float32)
    else:
        class_ids = np.argmax(class_scores, axis=1).astype(np.int32)
        scores = class_scores[np.arange(class_scores.shape[0]), class_ids]

    keep_mask = scores >= confidence
    if not np.any(keep_mask):
        return []

    xywh = xywh[keep_mask]
    scores = scores[keep_mask]
    class_ids = class_ids[keep_mask]

    cx = xywh[:, 0]
    cy = xywh[:, 1]
    box_w = xywh[:, 2]
    box_h = xywh[:, 3]
    x1 = np.rint((cx - box_w / 2.0 - pad_x) / scale).astype(np.int32)
    y1 = np.rint((cy - box_h / 2.0 - pad_y) / scale).astype(np.int32)
    width = np.rint(box_w / scale).astype(np.int32)
    height = np.rint(box_h / scale).astype(np.int32)

    x1 = np.clip(x1, 0, frame_w - 1)
    y1 = np.clip(y1, 0, frame_h - 1)
    width = np.minimum(np.maximum(width, 0), frame_w - x1)
    height = np.minimum(np.maximum(height, 0), frame_h - y1)

    valid = (width > 0) & (height > 0)
    if not np.any(valid):
        return []
    boxes = np.stack([x1[valid], y1[valid], width[valid], height[valid]], axis=1)
    scores = scores[valid]
    class_ids = class_ids[valid]

    keep_indices = []
    for class_id in np.unique(class_ids):
        indices = np.flatnonzero(class_ids == class_id)
        keep = cv2.dnn.NMSBoxes(boxes[indices].tolist(), scores[indices].astype(float).tolist(),
                                confidence, nms_iou_threshold)
        keep_indices.extend(int(indices[index]) for index in _nms_keep_indices(keep))
    keep_indices.sort(key=lambda index: float(scores[index]), reverse=True)
    if not keep_indices:
        return []

    raw_detections: list[RawDetection] = []
    for index in keep_indices:
        class_id = int(class_ids[index])
        label = class_names[class_id] if class_id < len(class_names) else str(class_id)
        box = boxes[index]
        raw_detections.append(
            RawDetection(
                label=label,
                bbox=(int(box[0]), int(box[1]), int(box[2]), int(box[3])),
                confidence=float(scores[index]),
            )
        )
    return raw_detections


@dataclass
class FrameEvent:
    frame: Any
    detection: DetectionPayload


@dataclass
class DetectionResult:
    events: list[FrameEvent]
    preview_frame: Any
    target_count: int = 0
    tracked_objects: list[TrackedObject] | None = None


@dataclass
class RawDetection:
    label: str
    bbox: tuple[int, int, int, int]
    confidence: float


class SnapshotManager:
    def __init__(
        self,
        directory: str,
        public_base_url: str,
        jpeg_quality: int,
        max_files: int,
        max_total_bytes: int,
    ) -> None:
        self.directory = Path(directory)
        self.public_base_url = public_base_url.rstrip("/")
        self.jpeg_quality = jpeg_quality
        self.max_files = max_files
        self.max_total_bytes = max_total_bytes

    def save(self, frame) -> tuple[str, str | None] | None:
        timestamp = datetime.now().astimezone().strftime("%Y%m%dT%H%M%S%f%z")
        file_name = f"event-{timestamp}-{uuid4().hex[:8]}.jpg"
        path = self.directory / file_name
        ok = cv2.imwrite(str(path), frame, [int(cv2.IMWRITE_JPEG_QUALITY), self.jpeg_quality])
        if not ok:
            return None
        self.cleanup()
        if self.public_base_url:
            return str(path.resolve()), f"{self.public_base_url}/{file_name}"
        return str(path.resolve()), None

    def cleanup(self) -> None:
        try:
            snapshots = sorted(
                (
                    item
                    for item in self.directory.glob("event-*.jpg")
                    if item.is_file()
                ),
                key=lambda item: item.stat().st_mtime,
                reverse=True,
            )
        except OSError as exc:
            LOGGER.warning("snapshot cleanup skipped: %s", exc)
            return

        total_bytes = 0
        to_remove: list[Path] = []
        for index, snapshot in enumerate(snapshots):
            try:
                size = snapshot.stat().st_size
            except OSError:
                continue
            if index == 0:
                total_bytes += size
                continue
            keep_by_count = self.max_files <= 0 or index < self.max_files
            keep_by_size = self.max_total_bytes <= 0 or total_bytes + size <= self.max_total_bytes
            if keep_by_count and keep_by_size:
                total_bytes += size
                continue
            to_remove.append(snapshot)

        for snapshot in to_remove:
            try:
                snapshot.unlink()
            except OSError as exc:
                LOGGER.warning("failed to remove old snapshot path=%s error=%s", snapshot, exc)


class YoloDetector:
    def __init__(
        self,
        config: AppConfig,
        *,
        model_config: ModelConfig | None = None,
        target_labels: list[str] | None = None,
        event_labels: list[str] | None = None,
        emit_events: bool = True,
    ) -> None:
        self.config = config
        self.model_config = model_config or config.model
        classes = sorted(set(self.model_config.classes or []) | DETECTION_CLASSES)
        self.target_labels = {item.lower() for item in (target_labels or classes)}
        configured_event_labels = event_labels if event_labels is not None else list(VEHICLE_CLASSES)
        self.event_labels = {item.lower() for item in configured_event_labels}
        self.emit_events = emit_events
        self.class_names = list(COCO80_CLASS_NAMES)
        self._inference_lock = threading.RLock()
        self.model_backend = self._resolve_backend(self.model_config.backend, self.model_config.path)
        self.last_timing = InferenceTiming()
        self._onnx_providers_label = ""
        self.inference_providers: list[str] = []
        self.onnxruntime_path = ""
        self.onnxruntime_version = ""
        self.model = self._load_model()
        self.snapshot_manager = SnapshotManager(
            config.snapshot.directory,
            config.snapshot.public_base_url,
            config.snapshot.jpeg_quality,
            config.snapshot.max_files,
            config.snapshot.max_total_bytes,
        )
        self.tracker = IoUTracker(
            iou_threshold=config.detection.tracker_iou_threshold,
            track_ttl_seconds=config.detection.track_ttl_seconds,
        )
        self.alert_policy = VehicleAlertPolicy(
            confirm_frames=config.detection.event_confirm_frames,
            window_seconds=config.detection.event_confirmation_window_seconds,
            repeat_seconds=config.detection.vehicle_repeat_seconds,
            track_ttl_seconds=config.detection.track_ttl_seconds,
        )
        self.camera_motion = CameraMotionCompensator()
        self._frame_id = 0

    def _resolve_backend(self, backend: str, model_path: str) -> str:
        normalized = backend.lower()
        if normalized != "auto":
            return normalized
        suffix = Path(model_path).suffix.lower()
        if suffix == ".onnx":
            return "opencv_dnn"
        return "ultralytics"

    def _load_model(self) -> Any:
        if self.model_backend == "opencv_dnn":
            try:
                net = cv2.dnn.readNetFromONNX(self.model_config.path)
                net.setPreferableBackend(cv2.dnn.DNN_BACKEND_OPENCV)
                net.setPreferableTarget(cv2.dnn.DNN_TARGET_CPU)
                LOGGER.info("loaded ONNX model with OpenCV DNN: %s", self.model_config.path)
                return net
            except cv2.error as exc:
                LOGGER.warning("OpenCV DNN failed to load ONNX, falling back to onnxruntime: %s", exc)
                self.model_backend = "onnxruntime"

        if self.model_backend == "onnxruntime":
            import onnxruntime as ort

            self.onnxruntime_path = str(Path(ort.__file__).resolve())
            self.onnxruntime_version = str(ort.__version__)

            session_options = ort.SessionOptions()
            session_options.intra_op_num_threads = 2
            session_options.inter_op_num_threads = 1
            session_options.execution_mode = ort.ExecutionMode.ORT_SEQUENTIAL
            # At 2/5 Hz inference, ORT worker spinning wastes CPU between runs.
            session_options.add_session_config_entry("session.intra_op.allow_spinning", "0")
            session_options.add_session_config_entry("session.inter_op.allow_spinning", "0")
            providers = self._onnxruntime_providers(ort)
            try:
                session = ort.InferenceSession(
                    self.model_config.path,
                    sess_options=session_options,
                    providers=providers,
                )
            except Exception:
                LOGGER.exception(
                    "onnxruntime session failed with requested providers=%s, falling back to CUDA/CPU",
                    providers,
                )
                session = self._onnxruntime_session_with_fallback(ort, session_options)
            self.inference_providers = list(session.get_providers())
            self._validate_onnx_output_classes(session)
            self._onnx_providers_label = ",".join(self.inference_providers)
            if not self.gpu_inference_active and not self.model_config.allow_cpu_fallback:
                raise RuntimeError(
                    "GPU inference is unavailable and model.allow_cpu_fallback is false; "
                    f"active providers={self.inference_providers}"
                )
            if (
                self.model_config.tensorrt_enabled
                and TENSORRT_PROVIDER not in session.get_providers()
            ):
                LOGGER.error(
                    "TensorRT was requested but is not active, session providers=%s",
                    session.get_providers(),
                )
            LOGGER.info(
                "loaded ONNX model with onnxruntime: %s ort_version=%s ort_path=%s providers=%s "
                "tensorrt_enabled=%s cache=%s",
                self.model_config.path,
                self.onnxruntime_version,
                self.onnxruntime_path,
                self.inference_providers,
                self.model_config.tensorrt_enabled,
                self.model_config.tensorrt_engine_cache_path,
            )
            if not self.gpu_inference_active:
                LOGGER.critical(
                    "vision_provider_degraded reason=gpu_provider_unavailable providers=%s "
                    "ort_version=%s ort_path=%s",
                    self.inference_providers,
                    self.onnxruntime_version,
                    self.onnxruntime_path,
                )
            return session

        if self.model_backend == "ultralytics":
            from ultralytics import YOLO

            LOGGER.info("loaded Ultralytics model: %s", self.model_config.path)
            return YOLO(self.model_config.path)

        raise ValueError(f"unsupported model backend: {self.model_backend}")

    def _validate_onnx_output_classes(self, session) -> None:
        """Fail fast when a model is not compatible with the COCO-80 table."""
        outputs = session.get_outputs()
        if not outputs:
            raise RuntimeError("ONNX model has no outputs")
        shape = list(getattr(outputs[0], "shape", []) or [])
        numeric = [int(value) for value in shape if isinstance(value, int) and value > 4]
        feature_count = next((value for value in numeric if value >= 5 and value <= 256), None)
        if feature_count is None:
            LOGGER.warning("cannot validate ONNX output classes shape=%s", shape)
            return
        class_count = feature_count - 4
        if class_count != len(self.class_names):
            raise RuntimeError(
                "ONNX class count does not match deployed COCO mapping: "
                f"model={class_count} mapping={len(self.class_names)}"
            )

    def _cuda_cpu_providers(self, ort) -> list[str]:
        available = set(ort.get_available_providers())
        providers: list[str] = []
        if CUDA_PROVIDER in available:
            providers.append(CUDA_PROVIDER)
        if self.model_config.allow_cpu_fallback:
            providers.append(CPU_PROVIDER)
        if not providers:
            raise RuntimeError(
                "no CUDA provider is available and model.allow_cpu_fallback is false"
            )
        return providers

    def _onnxruntime_providers(self, ort) -> list:
        fallback = self._cuda_cpu_providers(ort)
        if not self.model_config.tensorrt_enabled:
            LOGGER.info("TensorRT disabled by config, using providers=%s", fallback)
            return fallback
        available = set(ort.get_available_providers())
        if TENSORRT_PROVIDER not in available:
            LOGGER.error(
                "TensorRT requested but %s is unavailable, falling back to %s",
                TENSORRT_PROVIDER,
                fallback,
            )
            return fallback
        cache_path = Path(self.model_config.tensorrt_engine_cache_path)
        try:
            cache_path.mkdir(parents=True, exist_ok=True)
        except OSError as exc:
            LOGGER.error(
                "cannot create TensorRT cache path=%s error=%s; falling back to %s",
                cache_path,
                exc,
                fallback,
            )
            return fallback
        LOGGER.info(
            "loading TensorRT engine cache=%s fp16=%s (first run may take several minutes)",
            cache_path,
            self.model_config.tensorrt_fp16,
        )
        return [
            (
                TENSORRT_PROVIDER,
                {
                    "device_id": 0,
                    "trt_fp16_enable": bool(self.model_config.tensorrt_fp16),
                    "trt_engine_cache_enable": True,
                    "trt_engine_cache_path": str(cache_path),
                },
            ),
            *fallback,
        ]

    def _onnxruntime_session_with_fallback(self, ort, session_options):
        return ort.InferenceSession(
            self.model_config.path,
            sess_options=session_options,
            providers=self._cuda_cpu_providers(ort),
        )

    @property
    def gpu_inference_active(self) -> bool:
        return any(
            provider in {TENSORRT_PROVIDER, CUDA_PROVIDER}
            for provider in self.inference_providers
        )

    def _open_gstreamer_capture(self) -> cv2.VideoCapture | None:
        try:
            pipeline = build_gstreamer_rtsp_pipeline(self.config.video)
        except ValueError as exc:
            LOGGER.error("hardware RTSP pipeline is unavailable: %s", exc)
            return None
        LOGGER.info(
            "opening RTSP with NVIDIA hardware decoding codec=%s latency_ms=%d "
            "drop_frame_interval=%d",
            self.config.video.rtsp_codec,
            self.config.video.rtsp_latency_ms,
            self.config.video.hardware_decode_drop_frame_interval,
        )
        capture = cv2.VideoCapture(pipeline, cv2.CAP_GSTREAMER)
        if capture.isOpened():
            LOGGER.info("RTSP capture backend active: gstreamer-nvv4l2decoder")
            return capture
        capture.release()
        LOGGER.error("NVIDIA hardware RTSP capture failed; falling back to OpenCV FFmpeg")
        return None

    def open_capture(self) -> cv2.VideoCapture:
        source = self.config.video.source
        if isinstance(source, str) and source.startswith("rtsp://"):
            capture_backend = str(self.config.video.capture_backend).strip().lower()
            if capture_backend not in {"auto", "gstreamer", "ffmpeg"}:
                LOGGER.error(
                    "unknown capture backend=%s; using auto",
                    self.config.video.capture_backend,
                )
                capture_backend = "auto"
            if capture_backend in {"auto", "gstreamer"}:
                capture = self._open_gstreamer_capture()
                if capture is not None:
                    return capture
            transport = self.config.video.rtsp_transport
            open_timeout_us = self.config.video.open_timeout_seconds * 1_000_000
            os.environ["OPENCV_FFMPEG_CAPTURE_OPTIONS"] = (
                f"rtsp_transport;{transport}|stimeout;{open_timeout_us}"
            )
            LOGGER.info(
                "using ffmpeg rtsp options transport=%s open_timeout=%ss read_timeout=%ss",
                transport,
                self.config.video.open_timeout_seconds,
                self.config.video.read_timeout_seconds,
            )
            capture = cv2.VideoCapture(source, cv2.CAP_FFMPEG)
            if hasattr(cv2, "CAP_PROP_OPEN_TIMEOUT_MSEC"):
                capture.set(cv2.CAP_PROP_OPEN_TIMEOUT_MSEC, self.config.video.open_timeout_seconds * 1000)
            if hasattr(cv2, "CAP_PROP_READ_TIMEOUT_MSEC"):
                capture.set(cv2.CAP_PROP_READ_TIMEOUT_MSEC, self.config.video.read_timeout_seconds * 1000)
        else:
            capture = cv2.VideoCapture(source)
        capture.set(cv2.CAP_PROP_FRAME_WIDTH, self.config.video.width)
        capture.set(cv2.CAP_PROP_FRAME_HEIGHT, self.config.video.height)
        return capture

    def _bicycle_event_candidates(
        self, detections: list[TrackingDetection] | list[TrackedObject]
    ) -> list[TrackingDetection] | list[TrackedObject]:
        return [item for item in detections if item.label in self.event_labels]

    def _build_bicycle_event(self, frame, candidate: TrackingDetection | TrackedObject) -> FrameEvent:
        x1, y1, width, height = candidate.bbox
        bbox = BoundingBox(x=x1, y=y1, width=width, height=height)
        detection = DetectionPayload(
            type=self.config.detection.event_type,
            label=self.config.detection.event_label,
            confidence=round(candidate.confidence, 4),
            risk_level=self.config.detection.risk_level,
            object_class=candidate.label,
            track_id=getattr(candidate, "track_id", None),
            bbox=bbox,
            event_time=now_iso(),
        )
        return FrameEvent(frame=frame.copy(), detection=detection)

    def _confirmed_bicycle_events(
        self,
        frame,
        detections: list[TrackingDetection] | list[TrackedObject],
        now: float | None = None,
    ) -> list[FrameEvent]:
        now = time.monotonic() if now is None else now
        if not self.emit_events:
            return []
        self.alert_policy.expire(now)
        candidates = self._bicycle_event_candidates(detections)
        events = []
        for candidate in candidates:
            metadata = self.alert_policy.observe(candidate.track_id, self._frame_id, now)
            if metadata:
                event = self._build_bicycle_event(frame, candidate)
                for key, value in metadata.items():
                    setattr(event.detection, key, value)
                events.append(event)
                LOGGER.info("vehicle alert confirmed track_id=%s class=%s instance=%s frames=%d",
                            candidate.track_id, candidate.label, metadata['alert_instance_id'], metadata['confirmed_frames'])
        return events

    def detect(self, frame, *, frame_id=None, observed_at=None) -> DetectionResult:
        now = time.monotonic() if observed_at is None else observed_at
        self._frame_id = self._frame_id + 1 if frame_id is None else frame_id
        raw_detections = self._predict(frame)
        vehicle_boxes = []
        filtered = []
        for item in sorted(raw_detections, key=lambda item: item.confidence, reverse=True):
            if item.label in VEHICLE_CLASSES:
                if any(bbox_iou(item.bbox, previous) > 0.85 for previous in vehicle_boxes):
                    continue
                vehicle_boxes.append(item.bbox)
            filtered.append(item)
        raw_detections = filtered
        preview_frame = frame.copy()
        target_detections: list[TrackingDetection] = []

        for raw in raw_detections:
            label = raw.label.lower()
            x1, y1, width, height = raw.bbox
            x2 = x1 + width
            y2 = y1 + height
            is_target = label in self.target_labels and width * height >= self.config.detection.min_box_area
            color = (0, 220, 0) if is_target else (160, 160, 160)
            cv2.rectangle(preview_frame, (x1, y1), (x2, y2), color, 2)
            cv2.putText(
                preview_frame,
                f"{label} {raw.confidence:.2f}",
                (x1, max(25, y1 - 10)),
                cv2.FONT_HERSHEY_SIMPLEX,
                0.7,
                color,
                2,
                cv2.LINE_AA,
            )

            if not is_target:
                continue

            target_detections.append(
                TrackingDetection(
                    bbox=raw.bbox,
                    label=label,
                    confidence=raw.confidence,
                    appearance=self._appearance_histogram(frame, raw.bbox),
                )
            )

        transform = None
        if self.config.detection.camera_motion_compensation_enabled:
            transform = self.camera_motion.update(frame, [item.bbox for item in raw_detections], now)
        tracked_targets = self.tracker.update(target_detections, now, camera_transform=transform)
        for track in tracked_targets:
            x1, y1, width, height = track.bbox
            y2 = y1 + height
            cv2.putText(
                preview_frame,
                track.track_id,
                (x1, min(preview_frame.shape[0] - 10, y2 + 24)),
                cv2.FONT_HERSHEY_SIMPLEX,
                0.65,
                (0, 220, 0),
                2,
                cv2.LINE_AA,
            )

        events = self._confirmed_bicycle_events(frame, tracked_targets, now)
        return DetectionResult(
            events=events,
            preview_frame=preview_frame,
            target_count=len(tracked_targets),
            tracked_objects=tracked_targets,
        )

    @staticmethod
    def _appearance_histogram(frame, bbox):
        x, y, w, h = bbox
        patch = frame[max(0, y):max(0, y+h), max(0, x):max(0, x+w)]
        if not patch.size:
            return None
        hsv = cv2.cvtColor(patch, cv2.COLOR_BGR2HSV)
        histogram = cv2.calcHist([hsv], [0, 1], None, [16, 16], [0, 180, 0, 256])
        return cv2.normalize(histogram, histogram).astype('float32')

    def _predict(self, frame, *, confidence: float | None = None) -> list[RawDetection]:
        with self._inference_lock:
            if self.model_backend == "opencv_dnn":
                return self._predict_opencv_dnn(frame, confidence=confidence)
            if self.model_backend == "onnxruntime":
                return self._predict_onnxruntime(frame, confidence=confidence)
            return self._predict_ultralytics(frame, confidence=confidence)

    def _predict_ultralytics(self, frame, *, confidence: float | None = None) -> list[RawDetection]:
        results = self.model.predict(
            frame,
            conf=self.model_config.confidence if confidence is None else confidence,
            imgsz=self.model_config.image_size,
            device=self.model_config.device or None,
            verbose=False,
        )
        if not results:
            return []

        result = results[0]
        names = result.names
        raw_detections: list[RawDetection] = []
        for box in result.boxes:
            class_id = int(box.cls[0].item())
            label = str(names[class_id]).lower()
            x1, y1, x2, y2 = [int(value) for value in box.xyxy[0].tolist()]
            width = max(0, x2 - x1)
            height = max(0, y2 - y1)
            confidence = float(box.conf[0].item())
            raw_detections.append(
                RawDetection(label=label, bbox=(x1, y1, width, height), confidence=confidence)
            )
        self.last_timing = InferenceTiming(providers="ultralytics")
        return raw_detections

    def _predict_opencv_dnn(self, frame, *, confidence: float | None = None) -> list[RawDetection]:
        preprocess_started = time.perf_counter()
        input_image, scale, pad_x, pad_y = letterbox(frame, self.model_config.image_size)
        blob = cv2.dnn.blobFromImage(
            input_image,
            1 / 255.0,
            (self.model_config.image_size, self.model_config.image_size),
            swapRB=True,
            crop=False,
        )
        preprocess_seconds = time.perf_counter() - preprocess_started
        run_started = time.perf_counter()
        self.model.setInput(blob)
        outputs = self.model.forward()
        session_run_seconds = time.perf_counter() - run_started
        predictions = outputs[0] if isinstance(outputs, tuple) else outputs
        parse_started = time.perf_counter()
        detections = self._parse_yolo_predictions(predictions, frame, scale, pad_x, pad_y, confidence=confidence)
        self.last_timing = InferenceTiming(
            preprocess_seconds=preprocess_seconds,
            session_run_seconds=session_run_seconds,
            parse_seconds=time.perf_counter() - parse_started,
            providers="opencv_dnn",
        )
        return detections

    def _predict_onnxruntime(self, frame, *, confidence: float | None = None) -> list[RawDetection]:
        preprocess_started = time.perf_counter()
        input_image, scale, pad_x, pad_y = letterbox(frame, self.model_config.image_size)
        blob = cv2.dnn.blobFromImage(
            input_image,
            1 / 255.0,
            (self.model_config.image_size, self.model_config.image_size),
            swapRB=True,
            crop=False,
        )
        preprocess_seconds = time.perf_counter() - preprocess_started
        run_started = time.perf_counter()
        input_name = self.model.get_inputs()[0].name
        output_name = self.model.get_outputs()[0].name
        predictions = self.model.run([output_name], {input_name: blob})[0]
        session_run_seconds = time.perf_counter() - run_started
        parse_started = time.perf_counter()
        detections = self._parse_yolo_predictions(predictions, frame, scale, pad_x, pad_y, confidence=confidence)
        self.last_timing = InferenceTiming(
            preprocess_seconds=preprocess_seconds,
            session_run_seconds=session_run_seconds,
            parse_seconds=time.perf_counter() - parse_started,
            providers=self._onnx_providers_label,
        )
        return detections

    def _parse_yolo_predictions(
        self, predictions, frame, scale: float, pad_x: int, pad_y: int, *, confidence: float | None = None
    ) -> list[RawDetection]:
        frame_h, frame_w = frame.shape[:2]
        return parse_yolo_predictions(
            predictions,
            frame_h=frame_h,
            frame_w=frame_w,
            scale=scale,
            pad_x=pad_x,
            pad_y=pad_y,
            confidence=self.model_config.confidence if confidence is None else confidence,
            nms_iou_threshold=self.model_config.nms_iou_threshold,
            class_names=self.class_names,
        )

    def diagnose_image(self, frame) -> tuple[dict, Any]:
        """Run a side-effect-free one-frame diagnosis for the vehicle alert group.

        All bicycle/motorcycle/car/truck boxes are returned and drawn. The legacy
        top-level result remains the highest-confidence target so callers
        which expect one summary keep working.
        """
        probe_confidence = 0.01
        candidates = [
            item for item in self._predict(frame, confidence=probe_confidence)
            if item.label in VEHICLE_ALERT_CLASSES
        ]
        annotated = frame.copy()
        result = {
            "provider": self.last_timing.providers,
            "model_path": self.model_config.path,
            "image_size": self.model_config.image_size,
            "confidence_threshold": self.model_config.confidence,
            "min_box_area": self.config.detection.min_box_area,
            "confirm_frames": self.config.detection.event_confirm_frames,
            "event_cooldown_seconds": self.config.detection.event_cooldown_seconds,
            "probe_confidence": probe_confidence,
        }
        if not candidates:
            result.update({"result_code": "not_detected", "bbox": {}, "bbox_area": 0})
            return result, annotated

        detections = []
        for candidate in candidates:
            x, y, width, height = candidate.bbox
            area = width * height
            if candidate.confidence < self.model_config.confidence:
                result_code, color = "below_confidence", (0, 165, 255)
            elif area < self.config.detection.min_box_area:
                result_code, color = "below_min_box_area", (0, 165, 255)
            else:
                result_code, color = "passed_single_frame", (0, 220, 0)
            detections.append({
                "detected_class": candidate.label,
                "confidence": round(candidate.confidence, 4),
                "bbox": {"x": x, "y": y, "width": width, "height": height},
                "bbox_area": area,
                "result_code": result_code,
            })
            cv2.rectangle(annotated, (x, y), (x + width, y + height), color, 2)
            cv2.putText(
                annotated,
                f"{candidate.label} {candidate.confidence:.2f} {area}px2 {result_code}",
                (x, max(24, y - 8)),
                cv2.FONT_HERSHEY_SIMPLEX,
                0.55,
                color,
                2,
                cv2.LINE_AA,
            )

        best = max(candidates, key=lambda item: item.confidence)
        x, y, width, height = best.bbox
        area = width * height
        result.update({
            "detected_class": best.label,
            "confidence": round(best.confidence, 4),
            "bbox": {"x": x, "y": y, "width": width, "height": height},
            "bbox_area": area,
        })
        if best.confidence < self.model_config.confidence:
            result_code, color = "below_confidence", (0, 165, 255)
        elif area < self.config.detection.min_box_area:
            result_code, color = "below_min_box_area", (0, 165, 255)
        else:
            result_code, color = "passed_single_frame", (0, 220, 0)
        result["result_code"] = result_code
        result["detections"] = detections
        return result, annotated

    def enrich_with_snapshot(self, event: FrameEvent) -> FrameEvent:
        snapshot = self.snapshot_manager.save(event.frame)
        if snapshot:
            local_path, snapshot_url = snapshot
            event.detection.local_snapshot_path = local_path
            if snapshot_url:
                event.detection.snapshot_url = snapshot_url
        return event

    def annotate_status(self, frame, *, fps: float, target_count: int) -> Any:
        annotated = frame.copy()
        lines = [f"target_count: {target_count}"]
        if self.config.display.show_fps:
            lines.append(f"fps: {fps:.2f}")

        for index, text in enumerate(lines):
            y = 30 + (index * 28)
            cv2.putText(
                annotated,
                text,
                (20, y),
                cv2.FONT_HERSHEY_SIMPLEX,
                0.8,
                (0, 255, 255),
                2,
                cv2.LINE_AA,
            )
        return annotated

    def show_preview(self, frame) -> bool:
        if not self.config.display.enable:
            return True

        preview_frame = frame
        width = preview_frame.shape[1]
        if width > self.config.display.max_width:
            scale = self.config.display.max_width / width
            preview_frame = cv2.resize(preview_frame, None, fx=scale, fy=scale)

        cv2.imshow(self.config.display.window_name, preview_frame)
        key = cv2.waitKey(1) & 0xFF
        return key not in (27, ord("q"))
