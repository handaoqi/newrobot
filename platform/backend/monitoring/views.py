import base64
import hashlib
import io
import json
import logging
import shutil
import math
import time
import uuid
import zipfile
import yaml
from pathlib import Path
from collections.abc import Mapping
from datetime import datetime, time as datetime_time, timedelta
from urllib.error import HTTPError, URLError
from urllib.request import Request, urlopen

from django.conf import settings
from django.contrib.auth import authenticate, get_user_model
from django.core.files.base import ContentFile
from django.http import FileResponse, HttpResponse, HttpResponseForbidden, StreamingHttpResponse
from django.db import IntegrityError, OperationalError, close_old_connections, transaction
from django.db.models import Case, Count, IntegerField, Max, Min, Prefetch, Q, When
from django.db.models.deletion import ProtectedError
from django.shortcuts import get_object_or_404
from django.urls import reverse
from django.utils.dateparse import parse_date, parse_datetime
from django.utils import timezone
from rest_framework import permissions, status
from rest_framework.authtoken.models import Token
from rest_framework.decorators import api_view, permission_classes
from rest_framework.exceptions import ValidationError
from rest_framework.response import Response
from rest_framework.views import APIView

from .models import (
    AlertSkillBinding,
    BicycleDetectionTestImage,
    BicycleDetectionTestRun,
    InspectionEvent,
    CalendarDay,
    DebugLogSession,
    MediaAsset,
    PatrolLoopSession,
    PatrolTask,
    PatrolSchedule,
    Robot,
    RemoteCommand,
    RobotPersonDetectionState,
    RobotCommand,
    RecordedAudio,
    SpeechCategory,
    SpeechTemplate,
    SystemLog,
    RobotSession,
    RobotStatusLatest,
    RobotTelemetry,
    TaskExecution,
    ScheduleRun,
    TrajectoryPoint,
    MapData,
    MapSceneBuild,
    MapSceneInput,
    MapSceneReference,
    MapNavigationBoundary,
    MapSet,
    MapSetMember,
    PatrolRoute,
    Zone,
    Track,
)
from .permissions import IsAudioDeviceCredential, IsAuthenticatedOrDeviceCredential
from .map_loop_review import LoopReviewError, audit_map_package, normalize_thresholds
from .realtime import event_broker, sse_stream
from .services.alert_service import (
    AlertService,
    is_bicycle_detection,
    vehicle_parking_label,
    vehicle_parking_speech_text,
)
from .services.command_service import CommandService
from .services.docking_service import DockingDispatchError, dispatch_docking_task
from .services.schedule_service import ScheduleService
from .services.patrol_loop_service import PatrolLoopError, PatrolLoopService
from .services.task_service import TaskExecutionService, TaskStateError
from .services.navigation_boundary_service import boundary_payload, normalize_boundary_payload, point_allowed_by_boundary
from .services.map_scene_service import SceneArtifactError, build_scene_manifest, scene_cloud_path
from .services.map_grid_tools import denoise_package, grid_quality, preview_payload
from .services.system_log_service import emit_center_log
from .services import asr_service, tts_service
from .services.alert_skill_service import resolve_alert_template
from .services.bicycle_detection_test_service import (
    create_photo_detection_alert,
    expire_stalled_bicycle_detection_tests,
    purge_expired_bicycle_detection_tests,
)
from .serializers import (
    AlertSkillBindingSerializer,
    BicycleDetectionTestRunSerializer,
    AlertSkillPreviewSerializer,
    EventSerializer,
    DebugLogSessionSerializer,
    CalendarDaySerializer,
    MediaAssetSerializer,
    MediaUploadSerializer,
    PatrolTaskSerializer,
    PatrolTaskCreateSerializer,
    PatrolLoopSessionCreateSerializer,
    PatrolLoopEventSerializer,
    PatrolLoopSessionSerializer,
    PatrolScheduleSerializer,
    RobotCommandCreateSerializer,
    RobotCommandSerializer,
    RecordedAudioSerializer,
    SpeechCategorySerializer,
    SpeechTemplateSerializer,
    SpeechSynthesisSerializer,
    RobotDetailSerializer,
    RobotSerializer,
    RemoteCommandSerializer,
    TelemetryIngestSerializer,
    PersonDetectionIngestSerializer,
    MapDataSerializer,
    MapDataSummarySerializer,
    MapSetSerializer,
    MapSetSummarySerializer,
    PatrolRouteSerializer,
    PatrolRouteSummarySerializer,
    ZoneSerializer,
    TrackSerializer,
    TrackSummarySerializer,
    AlertTimelineSerializer,
    RobotSessionSerializer,
    RobotStatusSerializer,
    TaskExecutionActionSerializer,
    TaskExecutionSerializer,
    TaskExecutionSummarySerializer,
    TrajectoryPointSerializer,
    ScheduleRunSerializer,
    SystemLogSerializer,
)


# A detection can spend time in model inference and network transport.  Online
# status must therefore reflect when the platform last received a frame, not
# the camera-side timestamp embedded in that frame.
PERSON_DETECTION_STALE_SECONDS = 8


def _person_detection_is_stale(state: RobotPersonDetectionState) -> bool:
    return timezone.now() - state.updated_at > timedelta(seconds=PERSON_DETECTION_STALE_SECONDS)

User = get_user_model()
LOGGER = logging.getLogger(__name__)


def _request_trace_id(request):
    """Return the caller's workflow trace, rejecting malformed values."""
    value = str(request.headers.get("X-Trace-Id") or "").strip()
    if not value:
        return str(uuid.uuid4())
    try:
        return str(uuid.UUID(value))
    except ValueError:
        raise ValidationError({"trace_id": "X-Trace-Id 必须是合法 UUID"})


def _encode_log_cursor(row):
    raw = f"{row.occurred_at.isoformat()}|{row.id}"
    return base64.urlsafe_b64encode(raw.encode()).decode().rstrip("=")


def _decode_log_cursor(value):
    if not value:
        return None
    try:
        padded = str(value) + "=" * (-len(str(value)) % 4)
        occurred, identifier = base64.urlsafe_b64decode(padded.encode()).decode().rsplit("|", 1)
        parsed = parse_datetime(occurred)
        if parsed is None:
            raise ValueError("invalid timestamp")
        return parsed, uuid.UUID(identifier)
    except (TypeError, ValueError, UnicodeError):
        raise ValidationError({"cursor": "日志游标无效"})


def build_public_media_url(request, saved_path: str) -> str:
    media_url = settings.MEDIA_URL if settings.MEDIA_URL.startswith("/") else f"/{settings.MEDIA_URL}"
    media_path = f"{media_url.rstrip('/')}/{saved_path}"
    public_base_url = getattr(settings, "PUBLIC_BASE_URL", "")
    return f"{public_base_url}{media_path}" if public_base_url else request.build_absolute_uri(media_path)


def queue_bicycle_departure_speech(request, robot: Robot, detection: dict, event: InspectionEvent):
    if not settings.BICYCLE_AUTO_SPEECH_ENABLED or not is_bicycle_detection(detection):
        return None

    cutoff = timezone.now() - timedelta(seconds=settings.BICYCLE_AUTO_SPEECH_COOLDOWN_SECONDS)
    recent_filter = {
        "robot": robot,
        "action": "play_audio",
        "payload__source": "vision_bicycle_auto",
        "created_at__gte": cutoff,
    }
    if detection.get("alert_instance_id"):
        recent_filter = {"robot": robot, "action": "play_audio", "payload__source": "vision_bicycle_auto",
                         "payload__inspection_event_id": str(event.event_id)}
    if RobotCommand.objects.filter(**recent_filter).exists():
        return None

    template = resolve_alert_template("bicycle_alert", settings.BICYCLE_AUTO_SPEECH_TEMPLATE_NAME)
    if not template:
        LOGGER.warning("automatic bicycle speech template missing: %s", settings.BICYCLE_AUTO_SPEECH_TEMPLATE_NAME)
        return None

    _speech_text = vehicle_parking_speech_text(detection, template.text)
    _speech_label = vehicle_parking_label(detection)
    try:
        saved_path, cache_hit = tts_service.synthesize_speech(_speech_text)
    except Exception:
        LOGGER.exception("automatic bicycle speech synthesis failed robot=%s event=%s", robot.code, event.event_id)
        if detection.get("alert_instance_id"):
            raise
        return None

    with transaction.atomic():
        locked_robot = Robot.objects.select_for_update().get(pk=robot.pk)
        if RobotCommand.objects.filter(**{**recent_filter, "robot": locked_robot}).exists():
            return None
        return RobotCommand.objects.create(
            robot=locked_robot,
            action="play_audio",
            payload={
                "audio_url": build_public_media_url(request, saved_path),
                "audio_name": f"{_speech_label}自动播报" if detection.get("alert_instance_id") else template.name,
                "text": _speech_text,
                "source": "vision_bicycle_auto",
                "alert_skill": "bicycle_alert",
                "dual_output": True,
                "allow_single_fallback": True,
                "content_type": "audio/mpeg",
                "tts_cache_hit": cache_hit,
                "inspection_event_id": str(event.event_id),
                "object_class": detection.get("object_class", ""),
                "track_id": detection.get("track_id", ""),
                "alert_instance_id": detection.get("alert_instance_id"),
                "reminder_sequence": detection.get("reminder_sequence"),
            },
        )


def build_period_labels(days: int = 7):
    today = timezone.localdate()
    dates = [today - timezone.timedelta(days=offset) for offset in range(days - 1, -1, -1)]
    return dates


def serialize_trend(title, subtitle, unit, accent, points):
    latest = points[-1]["value"] if points else 0
    previous = points[-2]["value"] if len(points) > 1 else latest
    delta = latest - previous
    total = round(sum(item["value"] for item in points), 1) if points else 0
    return {
        "title": title,
        "subtitle": subtitle,
        "unit": unit,
        "accent": accent,
        "series": points,
        "summary": {
            "latest": latest,
            "delta": abs(delta),
            "direction": "较上一周期上升" if delta >= 0 else "较上一周期回落",
            "total": total,
            "average": round(total / len(points), 1) if points else 0,
        },
    }


def _daily_counts(queryset, date_field, dates):
    """按本地日期统计 queryset 行数，对齐到 `dates`，返回 [{"label","value"}]。"""
    buckets = {date: 0 for date in dates}
    for value in queryset.values_list(date_field, flat=True).iterator(chunk_size=2000):
        if value is None:
            continue
        local_date = timezone.localtime(value).date()
        if local_date in buckets:
            buckets[local_date] += 1
    return [{"label": date.strftime("%m-%d"), "value": buckets[date]} for date in dates]


def _daily_active_minutes(telemetry_qs, dates):
    """按本地日期统计遥测活跃时长（当日 max-min(reported_at) 分钟），无数据则 0。"""
    date_set = set(dates)
    spans = {date: [None, None] for date in dates}
    for reported_at in telemetry_qs.values_list("reported_at", flat=True).iterator(chunk_size=2000):
        if reported_at is None:
            continue
        local_dt = timezone.localtime(reported_at)
        day = local_dt.date()
        if day not in date_set:
            continue
        low, high = spans[day]
        spans[day][0] = local_dt if low is None else min(low, local_dt)
        spans[day][1] = local_dt if high is None else max(high, local_dt)
    result = []
    for date in dates:
        low, high = spans[date]
        minutes = round((high - low).total_seconds() / 60, 1) if low and high else 0
        result.append({"label": date.strftime("%m-%d"), "value": minutes})
    return result


def _haversine_km(lat1, lon1, lat2, lon2):
    radius = 6371.0
    phi1, phi2 = math.radians(lat1), math.radians(lat2)
    d_phi = math.radians(lat2 - lat1)
    d_lambda = math.radians(lon2 - lon1)
    a = math.sin(d_phi / 2) ** 2 + math.cos(phi1) * math.cos(phi2) * math.sin(d_lambda / 2) ** 2
    return 2 * radius * math.asin(math.sqrt(a))


def _daily_mileage_km(telemetry_qs, dates):
    """按本地日期统计相邻遥测点经纬度的 Haversine 累距（公里），无数据则 0。"""
    date_set = set(dates)
    distances = {date: 0.0 for date in dates}
    previous_points = {}
    rows = (
        telemetry_qs.filter(latitude__isnull=False, longitude__isnull=False)
        .values_list("reported_at", "latitude", "longitude")
        .order_by("reported_at")
    )
    for reported_at, lat, lon in rows.iterator(chunk_size=2000):
        if reported_at is None:
            continue
        day = timezone.localtime(reported_at).date()
        if day not in date_set:
            continue
        point = (float(lat), float(lon))
        previous = previous_points.get(day)
        if previous:
            distances[day] += _haversine_km(*previous, *point)
        previous_points[day] = point
    result = []
    for date in dates:
        result.append({"label": date.strftime("%m-%d"), "value": round(distances[date], 2)})
    return result


def _daily_telemetry_series(telemetry_qs, dates):
    """一次读取遥测点，同时计算每日活跃时长和经纬度累计里程。"""
    date_set = set(dates)
    spans = {date: [None, None] for date in dates}
    distances = {date: 0.0 for date in dates}
    previous_points = {}
    rows = (
        telemetry_qs.values_list("reported_at", "latitude", "longitude")
        .order_by("reported_at")
    )
    for reported_at, lat, lon in rows.iterator(chunk_size=2000):
        if reported_at is None:
            continue
        local_dt = timezone.localtime(reported_at)
        day = local_dt.date()
        if day not in date_set:
            continue
        low, high = spans[day]
        spans[day][0] = local_dt if low is None else min(low, local_dt)
        spans[day][1] = local_dt if high is None else max(high, local_dt)
        if lat is None or lon is None:
            continue
        point = (float(lat), float(lon))
        previous = previous_points.get(day)
        if previous:
            distances[day] += _haversine_km(*previous, *point)
        previous_points[day] = point

    active_minutes = []
    mileage = []
    for date in dates:
        low, high = spans[date]
        minutes = round((high - low).total_seconds() / 60, 1) if low and high else 0
        active_minutes.append({"label": date.strftime("%m-%d"), "value": minutes})
        mileage.append({"label": date.strftime("%m-%d"), "value": round(distances[date], 2)})
    return active_minutes, mileage


def request_force_delete(request) -> bool:
    value = request.query_params.get("force", request.data.get("force") if hasattr(request, "data") else "")
    return str(value).lower() in {"1", "true", "yes", "y"}


def _delete_file_fields(file_fields) -> None:
    for file_field in file_fields:
        if file_field:
            file_field.delete(save=False)


def _parse_simple_map_yaml(content: bytes) -> dict:
    metadata = {}
    for raw_line in content.decode("utf-8", errors="ignore").splitlines():
        line = raw_line.split("#", 1)[0].strip()
        if ":" not in line:
            continue
        key, value = line.split(":", 1)
        key = key.strip()
        value = value.strip().strip("'\"")
        if key == "resolution":
            try:
                metadata["resolution"] = float(value)
            except ValueError:
                pass
        elif key == "origin":
            try:
                metadata["origin"] = json.loads(value.replace("'", '"'))
            except json.JSONDecodeError:
                numbers = [item.strip() for item in value.strip("[]").split(",") if item.strip()]
                try:
                    metadata["origin"] = [float(item) for item in numbers]
                except ValueError:
                    pass
        elif key == "image":
            metadata["image"] = value
    return metadata


def _read_pgm_dimensions(content: bytes) -> tuple[int, int]:
    tokens = []
    for raw_line in content.splitlines():
        line = raw_line.split(b"#", 1)[0].strip()
        if not line:
            continue
        tokens.extend(line.split())
        if len(tokens) >= 3:
            break
    if len(tokens) < 3 or tokens[0] not in {b"P2", b"P5"}:
        return 0, 0
    try:
        return int(tokens[1]), int(tokens[2])
    except ValueError:
        return 0, 0


def _map_references(map_data: MapData) -> dict[str, int]:
    return {
        "路线": map_data.routes.count(),
        "禁区": map_data.zones.count(),
        "轨迹": map_data.tracks.count(),
        "任务执行记录": map_data.task_executions.count(),
        "告警事件": map_data.inspection_events.count(),
        "日历计划": map_data.calendar_schedules.count(),
    }


OFFLINE_ARTIFACT_SUFFIXES = {
    "meta": "_meta.json",
    "confidence": "_confidence.pgm",
    "semantic_layers": "_semantic_layers.json",
    "semantic_png": "_semantic_classes.png",
    "report": "_report.json",
}
OFFLINE_VIDEO_EXTS = (".mp4", ".webm", ".mov")


def _offline_file_kind(filename: str) -> str:
    """Classify an offline-mapping artifact by filename (server-side, preview only)."""
    base = str(filename or "").replace("\\", "/").rsplit("/", 1)[-1]
    low = base.lower()
    ext = Path(low).suffix
    if ext in OFFLINE_VIDEO_EXTS:
        return "process_video"
    if ext == ".pgm":
        if "confidence" in low or "conf" in low:
            return "confidence"
        if "raw" in low:
            return "raw_pgm"
        return "pgm"
    if ext in {".yaml", ".yml"}:
        return "yaml"
    if ext == ".pcd":
        return "pcd"
    if ext in {".png", ".jpg", ".jpeg", ".webp"}:
        if any(token in low for token in ("topdown", "semantic", "class")):
            return "semantic_png"
        return "image"
    if ext in {".txt", ".csv"}:
        return "txt"
    if ext == ".json":
        if "trace" in low:
            return "trace"
        if "manifest" in low:
            return "manifest"
        if "meta" in low:
            return "meta"
        if "semantic_layers" in low:
            return "semantic_layers"
        if "semantic" in low:
            return "scene_semantics"
        if "report" in low:
            return "report"
        return "json"
    return "other"


def _collect_offline_uploads(request) -> dict:
    buckets: dict[str, list] = {}
    for field_name in request.FILES.keys():
        for upload in request.FILES.getlist(field_name):
            kind = _offline_file_kind(getattr(upload, "name", ""))
            buckets.setdefault(kind, []).append(upload)
    return buckets


def _first_offline_upload(buckets: dict, *kinds):
    for kind in kinds:
        items = buckets.get(kind) or []
        if items:
            return items[0]
    return None


def _read_upload_bytes(upload) -> bytes:
    try:
        upload.seek(0)
    except Exception:
        pass
    data = upload.read()
    return data if isinstance(data, bytes) else bytes(data or b"")


def _map_activation_payload(map_data: MapData, request) -> dict:
    description = {}
    if map_data.description:
        try:
            description = json.loads(map_data.description)
        except (TypeError, json.JSONDecodeError):
            description = {}
    local_map_dir = description.get("source_map_dir", "") if isinstance(description, dict) else ""
    local_image_path = f"{local_map_dir}/map.pgm" if local_map_dir else ""
    if not local_map_dir:
        local_image_path = description.get("image", "") if isinstance(description, dict) else ""
        local_map_dir = local_image_path.rsplit("/", 1)[0] if local_image_path and "/" in local_image_path else ""
    if not local_map_dir and map_data.name:
        # Older uploaded maps did not store the edge-local image path in
        # description. Their name is the edge session directory, e.g.
        # 20260703_170635, so infer the local source directory from it.
        local_map_dir = f"/home/dogrobot/runtime/nx-edge/data/jszr/map/{map_data.name}"
        local_image_path = f"{local_map_dir}/map.pgm"
    map_version = f"legacy-mapdata-{map_data.id}"
    edit_metadata = map_data.edit_metadata if isinstance(map_data.edit_metadata, dict) else {}
    payload = {
        "map_id": str(map_data.id),
        "map_version": map_version,
        "map_name": map_data.name,
        "source_map_version": description.get("map_version", "") if isinstance(description, dict) else "",
        "local_map_dir": local_map_dir,
        "local_image_path": local_image_path,
        "pgm_url": request.build_absolute_uri(map_data.pgm_file.url) if map_data.pgm_file else "",
        "yaml_url": request.build_absolute_uri(map_data.yaml_file.url) if map_data.yaml_file else "",
        "package_url": request.build_absolute_uri(map_data.package_file.url) if map_data.package_file else "",
        "resolution": map_data.resolution,
        "origin": map_data.origin,
        "width": map_data.width,
        "height": map_data.height,
        "manual_edit": edit_metadata.get("mode") == "manual_cleanup",
        "pgm_sha256": _file_sha256(map_data.pgm_file.path) if map_data.pgm_file else "",
        "yaml_sha256": _file_sha256(map_data.yaml_file.path) if map_data.yaml_file else "",
        "package_sha256": _file_sha256(map_data.package_file.path) if map_data.package_file else "",
        "gnss_origin_yaml": description.get("gnss_origin_yaml", "") if isinstance(description, dict) else "",
        "map_manifest": description.get("map_manifest", {}) if isinstance(description, dict) else {},
        "coordinate_mode": map_data.coordinate_mode,
        "scene_scope": map_data.scene_scope,
        # Keep the map capability separate from the route's first-waypoint
        # correction mode. Edge must never interpret rtk_ndt as a waypoint
        # correction policy.
        "map_localization_mode": map_data.localization_mode,
        "origin_status": map_data.origin_status,
    }
    # Map capability and waypoint correction policy are different contracts.
    # When a route is activating a map, carry only the first waypoint's
    # correction mode into Edge; the map's rtk_ndt capability remains the
    # trusted-seed decision and must not become the waypoint mode.
    request_data = getattr(request, "data", None)
    if not isinstance(request_data, Mapping):
        request_data = getattr(request, "POST", None)
    if not isinstance(request_data, Mapping):
        request_data = {}
    waypoints = request_data.get("waypoints")
    if isinstance(waypoints, list) and waypoints:
        payload["waypoints"] = waypoints
    request_scene = request_data.get("scene_scope")
    request_coordinate = request_data.get("coordinate_mode")
    if request_scene:
        payload["scene_scope"] = str(request_scene).strip().lower()
    if request_coordinate:
        payload["coordinate_mode"] = str(request_coordinate).strip().lower()
    first_mode = request_data.get("localization_mode")
    if not first_mode and isinstance(waypoints, list) and waypoints:
        first = waypoints[0] if isinstance(waypoints[0], dict) else {}
        first_mode = first.get("localization_mode")
    if first_mode:
        payload["localization_mode"] = str(first_mode).strip().lower()
    else:
        payload["localization_mode"] = ""
    payload["map_activation_requires_waypoint_mode"] = True
    return payload


def _file_sha256(path: str) -> str:
    digest = hashlib.sha256()
    with open(path, "rb") as stream:
        for chunk in iter(lambda: stream.read(1024 * 1024), b""):
            digest.update(chunk)
    return digest.hexdigest()


def _inherit_confidence_layer(source: MapData, target: MapData) -> str:
    """派生图沿用源图的逐格置信度（同网格、同原点）。返回复制出的文件名，没有则空串。"""
    try:
        source_path = Path(source.pgm_file.path)
        target_path = Path(target.pgm_file.path)
    except (ValueError, AttributeError, NotImplementedError):
        return ""
    layer = source_path.with_name(source_path.stem + "_confidence.pgm")
    if not layer.is_file():
        return ""
    dest = target_path.with_name(target_path.stem + "_confidence.pgm")
    shutil.copyfile(layer, dest)
    return dest.name


def _parse_map_description(map_data: MapData) -> dict:
    try:
        value = json.loads(map_data.description or "{}")
    except (TypeError, json.JSONDecodeError):
        return {}
    return value if isinstance(value, dict) else {}


def _render_manual_cleanup(map_data: MapData, strokes) -> tuple[bytes, bytes, int, list[dict]]:
    from PIL import Image, ImageDraw

    if not map_data.pgm_file or not map_data.yaml_file:
        raise ValueError("地图缺少 PGM 或 YAML 文件")
    if not isinstance(strokes, list) or not strokes:
        raise ValueError("至少需要一条擦除轨迹")
    if len(strokes) > 500:
        raise ValueError("擦除轨迹过多，请分批保存")

    with Image.open(map_data.pgm_file.path) as source:
        image = source.convert("L")
    width, height = image.size
    if map_data.width and map_data.height and (width, height) != (map_data.width, map_data.height):
        raise ValueError("地图文件尺寸与数据库记录不一致")

    mask = Image.new("L", image.size, 0)
    draw = ImageDraw.Draw(mask)
    normalized = []
    total_points = 0
    resolution = max(float(map_data.resolution or 0.05), 0.001)
    for stroke in strokes:
        if not isinstance(stroke, dict):
            raise ValueError("擦除轨迹格式错误")
        points = stroke.get("points") or []
        if not isinstance(points, list) or not points:
            continue
        total_points += len(points)
        if total_points > 20000:
            raise ValueError("擦除采样点过多，请减少笔画后重试")
        diameter_m = float(stroke.get("diameter_m") or 0.5)
        if not 0.05 <= diameter_m <= 5.0:
            raise ValueError("画笔尺寸必须在 0.05m 到 5m 之间")
        parsed_points = []
        for point in points:
            if not isinstance(point, (list, tuple)) or len(point) != 2:
                raise ValueError("擦除坐标格式错误")
            x, y = float(point[0]), float(point[1])
            if not math.isfinite(x) or not math.isfinite(y):
                raise ValueError("擦除坐标必须是有限数字")
            parsed_points.append((min(max(x, 0.0), width - 1.0), min(max(y, 0.0), height - 1.0)))
        brush_px = max(1, round(diameter_m / resolution))
        if len(parsed_points) == 1:
            x, y = parsed_points[0]
            radius = brush_px / 2
            draw.ellipse((x - radius, y - radius, x + radius, y + radius), fill=255)
        else:
            draw.line(parsed_points, fill=255, width=brush_px, joint="curve")
            radius = brush_px / 2
            for x, y in (parsed_points[0], parsed_points[-1]):
                draw.ellipse((x - radius, y - radius, x + radius, y + radius), fill=255)
        normalized.append({
            "diameter_m": diameter_m,
            "points": [[round(x, 2), round(y, 2)] for x, y in parsed_points],
        })

    erased_cells = sum(1 for value in mask.getdata() if value)
    if erased_cells == 0:
        raise ValueError("擦除区域为空")
    image.paste(255, mask=mask)
    pgm_buffer = io.BytesIO()
    image.save(pgm_buffer, format="PPM")
    preview_buffer = io.BytesIO()
    image.save(preview_buffer, format="PNG", optimize=True)
    return pgm_buffer.getvalue(), preview_buffer.getvalue(), erased_cells, normalized


def _task_force_delete_counts(task: PatrolTask) -> dict[str, int]:
    execution_ids = list(task.executions.values_list("id", flat=True))
    schedule_ids = list(task.calendar_schedules.values_list("id", flat=True))
    return {
        "日历计划": len(schedule_ids),
        "计划运行记录": ScheduleRun.objects.filter(
            Q(schedule_id__in=schedule_ids) | Q(task_execution_id__in=execution_ids)
        ).count(),
        "任务执行记录": len(execution_ids),
        "轨迹": task.tracks.count(),
        "告警事件": InspectionEvent.objects.filter(task_execution_id__in=execution_ids).count(),
    }


def _force_delete_patrol_task(task: PatrolTask) -> dict[str, int]:
    active_executions = task.executions.filter(state__in=TaskExecution.ACTIVE_STATES)
    if active_executions.exists():
        raise ProtectedError("该巡检任务仍有执行中的记录，请先终止任务后再强制删除。", active_executions)
    counts = _task_force_delete_counts(task)
    execution_ids = list(task.executions.values_list("id", flat=True))
    schedule_ids = list(task.calendar_schedules.values_list("id", flat=True))
    with transaction.atomic():
        InspectionEvent.objects.filter(task_execution_id__in=execution_ids).delete()
        Track.objects.filter(task=task).delete()
        ScheduleRun.objects.filter(Q(schedule_id__in=schedule_ids) | Q(task_execution_id__in=execution_ids)).delete()
        task.calendar_schedules.all().delete()
        task.executions.all().delete()
        task.delete()
    return counts


def _force_delete_map(map_data: MapData) -> dict:
    route_ids = list(map_data.routes.values_list("id", flat=True))
    tasks = PatrolTask.objects.filter(route_id__in=route_ids)
    task_ids = list(tasks.values_list("id", flat=True))
    executions = TaskExecution.objects.filter(
        Q(map_data=map_data) | Q(route_id__in=route_ids) | Q(task_id__in=task_ids)
    )
    active_executions = executions.filter(state__in=TaskExecution.ACTIVE_STATES)
    if active_executions.exists():
        raise ProtectedError("该地图仍有关联任务正在执行，请先终止任务后再强制删除。", active_executions)

    execution_ids = list(executions.values_list("id", flat=True))
    schedules = PatrolSchedule.objects.filter(
        Q(map_data=map_data) | Q(route_id__in=route_ids) | Q(task_template_id__in=task_ids)
    )
    schedule_ids = list(schedules.values_list("id", flat=True))
    counts = {
        "路线": len(route_ids),
        "禁区": map_data.zones.count(),
        "轨迹": Track.objects.filter(Q(map_data=map_data) | Q(route_id__in=route_ids) | Q(task_id__in=task_ids)).count(),
        "巡检任务": len(task_ids),
        "任务执行记录": len(execution_ids),
        "日历计划": len(schedule_ids),
        "计划运行记录": ScheduleRun.objects.filter(
            Q(schedule_id__in=schedule_ids) | Q(task_execution_id__in=execution_ids)
        ).count(),
        "告警事件": InspectionEvent.objects.filter(
            Q(map_data=map_data) | Q(task_execution_id__in=execution_ids)
        ).count(),
    }
    files = [
        map_data.pgm_file,
        map_data.yaml_file,
        map_data.thumbnail,
        map_data.trajectory_file,
        map_data.mapping_trace,
        map_data.package_file,
    ]
    robot = map_data.robot
    was_active = map_data.active
    with transaction.atomic():
        InspectionEvent.objects.filter(Q(map_data=map_data) | Q(task_execution_id__in=execution_ids)).delete()
        Track.objects.filter(Q(map_data=map_data) | Q(route_id__in=route_ids) | Q(task_id__in=task_ids)).delete()
        ScheduleRun.objects.filter(Q(schedule_id__in=schedule_ids) | Q(task_execution_id__in=execution_ids)).delete()
        schedules.delete()
        executions.delete()
        tasks.delete()
        map_data.zones.all().delete()
        map_data.routes.all().delete()
        map_data.active = False
        map_data.save(update_fields=["active", "updated_at"])
        map_data.delete()
        fallback = None
        if was_active:
            fallback = MapData.objects.filter(robot=robot).order_by("-created_at").first()
            if fallback:
                MapData.objects.filter(active=True).update(active=False)
                fallback.active = True
                fallback.save(update_fields=["active", "updated_at"])
    _delete_file_fields(files)
    return {"deleted": counts, "fallback_active_map_id": fallback.id if was_active and fallback else None}


def build_analytics_payload():
    ensure_demo_seed()
    dates = build_period_labels(7)
    start_date = dates[0]
    # Use local-midnight bounds instead of __date__ filters, avoiding a
    # non-sargable date conversion and limiting the rows returned to 7 days.
    start_at = timezone.make_aware(datetime.combine(start_date, datetime.min.time()))
    end_at = timezone.make_aware(datetime.combine(dates[-1] + timedelta(days=1), datetime.min.time()))

    events = InspectionEvent.objects.filter(detected_at__gte=start_at, detected_at__lt=end_at)

    risk_weight_map = {"high": 3, "medium": 2, "low": 1}
    risk_totals = {date: 0 for date in dates}
    for event in events.only("detected_at", "risk_level"):
        event_date = timezone.localtime(event.detected_at).date()
        if event_date in risk_totals:
            risk_totals[event_date] += risk_weight_map.get(event.risk_level, 1)

    # 逐日真实聚合（今天往前滚动 7 天，窗口外的历史数据不参与本次统计）。
    window_events = events
    window_snapshots = MediaAsset.objects.filter(
        media_type="snapshot", event_time__gte=start_at, event_time__lt=end_at
    )
    window_telemetry = RobotTelemetry.objects.filter(reported_at__gte=start_at, reported_at__lt=end_at)

    alert_series = _daily_counts(window_events, "detected_at", dates)
    detection_series = _daily_counts(window_snapshots, "event_time", dates)
    duration_series, mileage_series = _daily_telemetry_series(window_telemetry, dates)

    # 平均完成度：真实完成任务的航点完成比均值；无 completed 执行则无数据
    completion_ratios = [
        completed / total
        for completed, total in TaskExecution.objects.filter(
            state="completed",
            total_waypoints__gt=0,
            created_at__gte=start_at,
            created_at__lt=end_at,
        ).values_list("completed_waypoints", "total_waypoints").iterator(chunk_size=2000)
    ]
    if completion_ratios:
        completion_value = f"{round(sum(completion_ratios) / len(completion_ratios) * 100)}%"
    else:
        completion_value = "无相关数据"

    # 值守响应：已处理事件的平均响应时长；无已处理事件则无数据
    response_deltas = [
        (event.handled_at - event.detected_at).total_seconds()
        for event in events.filter(handled_at__isnull=False).only("handled_at", "detected_at").iterator(chunk_size=2000)
        if event.handled_at and event.detected_at and event.handled_at >= event.detected_at
    ]
    if response_deltas:
        response_value = f"{round(sum(response_deltas) / len(response_deltas) / 60)} 分钟"
    else:
        response_value = "无相关数据"

    online_robot_count = Robot.objects.filter(status="online").count()

    return {
        "updated_at": timezone.now(),
        "cards": [
            {
                "title": "累计预警",
                "value": f"{sum(item['value'] for item in alert_series)} 次",
                "note": "近 7 个统计周期内的异常提醒总量",
            },
            {
                "title": "检测识别",
                "value": f"{sum(item['value'] for item in detection_series)} 次",
                "note": "近 7 个统计周期内的识别抓拍总量",
            },
            {
                "title": "平均完成度",
                "value": completion_value,
                "note": "近 7 个统计周期内已完成任务执行的航点完成度均值",
            },
            {
                "title": "值守响应",
                "value": response_value,
                "note": f"当前在线设备 {online_robot_count} 台，均值取自近 7 个统计周期内已处理事件响应时长",
            },
        ],
        "trends": [
            serialize_trend("预警次数趋势", "观察异常波动，辅助值班优先级调整", "次", "#fb7b4d", alert_series),
            serialize_trend("检测次数趋势", "衡量视觉识别活跃度与场景复杂度", "次", "#2d8cff", detection_series),
            serialize_trend("巡检时长趋势", "追踪机器人投入时长与排班负荷", "分钟", "#19b97f", duration_series),
            serialize_trend("执行里程趋势", "按任务节奏估算巡检覆盖范围变化", "公里", "#7b6cff", mileage_series),
        ],
        "risk_weights": [
            {"label": date.strftime("%m-%d"), "value": risk_totals.get(date, 0)} for date in dates
        ],
    }


def ensure_demo_seed(*, force: bool = False) -> None:
    if not force and not settings.ENABLE_DEMO_SEED:
        return
    if not User.objects.filter(username="operator").exists():
        User.objects.create_user(
            username="operator",
            password="admin123456",
            first_name="值班员",
            last_name="A",
            email="operator@example.com",
        )

    robot, created = Robot.objects.get_or_create(
        code="ZSL-1A-07",
        defaults={
            "name": "南入口巡检机器人",
            "location": "太阳宫公园南入口",
            "area": "主通道南入口",
            "status": "online",
            "mode": "auto",
            "battery_level": 78,
            "network_strength": 92,
            "speaker_volume": 84,
            "patrol_duration_minutes": 30,
            "today_alerts": 12,
            "current_task_name": "公园主通道例行巡检",
            "firmware_version": "1.0.0",
            "camera_id": "front",
            "stream_id": "dog_ZSL-1A-07_front",
            "play_urls": {
                "flv": "https://39.107.250.69/live/dog_ZSL-1A-07_front.live.flv",
                "hls": "https://39.107.250.69/live/dog_ZSL-1A-07_front/hls.m3u8",
            },
        },
    )
    if created:
        robot.stream_id = "dog_ZSL-1A-07_front"
        robot.save(update_fields=["stream_id", "play_urls", "updated_at"])
    demo_map = MapData.objects.filter(name="太阳宫园区 V1", robot=robot).order_by("id").first()
    if demo_map is None:
        demo_map = MapData.objects.create(
            name="太阳宫园区 V1",
            robot=robot,
            resolution=0.05,
            description="演示预置地图，现场建图后可替换为真实地图",
        )
    demo_route = (
        PatrolRoute.objects.filter(
            name="南门-主步道-牡丹园-活动广场",
            robot=robot,
            map_data=demo_map,
        )
        .order_by("id")
        .first()
    )
    if demo_route is None:
        demo_route = PatrolRoute.objects.create(
            name="南门-主步道-牡丹园-活动广场",
            robot=robot,
            map_data=demo_map,
            waypoints=[
                {"x": 0.0, "y": 0.0, "yaw": 0.0, "name": "南门"},
                {"x": 2.0, "y": 1.0, "yaw": 0.0, "name": "主步道"},
                {"x": 4.0, "y": 2.0, "yaw": 0.0, "name": "牡丹园"},
                {"x": 6.0, "y": 3.0, "yaw": 0.0, "name": "活动广场"},
            ],
            waypoint_names=["南门", "主步道", "牡丹园", "活动广场"],
            description="演示预置路线，现场建图后应重新绑定航点",
        )
    task = PatrolTask.objects.filter(
        name="公园主通道早间巡检",
        robot=robot,
    ).order_by("id").first()
    created_task = False
    if task is None:
        task = PatrolTask.objects.create(
            name="公园主通道早间巡检",
            robot=robot,
            route_name=demo_route.name,
            scheduled_start=timezone.now() - timezone.timedelta(hours=2),
            scheduled_end=timezone.now() + timezone.timedelta(hours=1),
            status="running",
            completion_rate=68,
            route=demo_route,
        )
        created_task = True
    if not created_task and task.route_id is None:
        task.route = demo_route
        task.route_name = demo_route.name
        task.save(update_fields=["route", "route_name", "updated_at"])
    PatrolSchedule.objects.get_or_create(
        name="每日早间日常巡检",
        robot=robot,
        task_template=task,
        route=demo_route,
        map_data=demo_map,
        defaults={
            "schedule_type": "daily",
            "time_of_day": datetime_time(9, 0),
            "priority": 10,
            "enabled": True,
            "note": "演示预置计划：每天 09:00 执行日常巡检",
        },
    )


class LoginView(APIView):
    permission_classes = [permissions.AllowAny]

    def post(self, request):
        ensure_demo_seed()
        username = request.data.get("username", "")
        password = request.data.get("password", "")
        user = authenticate(username=username, password=password)
        if not user:
            return Response({"detail": "用户名或密码错误"}, status=status.HTTP_400_BAD_REQUEST)
        token, _ = Token.objects.get_or_create(user=user)
        return Response(
            {
                "token": token.key,
                "user": {
                    "username": user.username,
                    "display_name": f"{user.first_name}{user.last_name}".strip() or user.username,
                    "is_staff": user.is_staff,
                },
            }
        )


class LogoutView(APIView):
    def post(self, request):
        request.auth.delete()
        return Response({"detail": "已退出登录"})


class ProfileView(APIView):
    def get(self, request):
        user = request.user
        return Response(
            {
                "username": user.username,
                "display_name": f"{user.first_name}{user.last_name}".strip() or user.username,
            }
        )


class DashboardOverviewView(APIView):
    def get(self, request):
        ensure_demo_seed()
        robots = Robot.objects.all()
        events = InspectionEvent.objects.all()
        today = timezone.localdate()
        today_events = events.filter(detected_at__date=today)
        today_alert_count = today_events.count()
        latest_robot = robots.first()
        latest_event = events.first()
        # 今日巡检时长：取最新机器人当日遥测活跃时长（max-min(reported_at) 分钟），无则 0
        today_patrol_minutes = 0
        if latest_robot:
            today_telemetry = RobotTelemetry.objects.filter(
                robot=latest_robot, reported_at__date=today
            )
            span = today_telemetry.aggregate(
                low=Min("reported_at"), high=Max("reported_at")
            )
            if span["low"] and span["high"]:
                today_patrol_minutes = round((span["high"] - span["low"]).total_seconds() / 60, 1)
        return Response(
            {
                "summary": {
                    "online_robot_count": robots.filter(status="online").count(),
                    "today_alert_count": today_alert_count,
                    "pending_event_count": events.filter(status="pending").count(),
                    "resolved_event_count": events.filter(status="resolved").count(),
                    "completed_task_count": PatrolTask.objects.filter(status="completed").count(),
                },
                "header": {
                    "device_code": latest_robot.code if latest_robot else "--",
                    "current_mode": latest_robot.get_mode_display() if latest_robot else "--",
                    "current_location": latest_robot.location if latest_robot else "--",
                    "today_alerts": today_alert_count,
                    "today_patrol_minutes": today_patrol_minutes,
                },
                "live_event": EventSerializer(latest_event, context={"request": request}).data
                if latest_event
                else None,
                "latest_robot": RobotDetailSerializer(latest_robot, context={"request": request}).data
                if latest_robot
                else None,
                "event_distribution": list(
                    events.values("status").annotate(total=Count("id")).order_by("status")
                ),
            }
        )


class DashboardAnalyticsView(APIView):
    def get(self, request):
        return Response(build_analytics_payload())


class RobotListView(APIView):
    permission_classes = [permissions.AllowAny]

    def get(self, request):
        ensure_demo_seed()
        robots = Robot.objects.select_related(
            "charging_map", "charging_route", "latest_status"
        ).annotate(
            today_alert_count=Count(
                "events", filter=Q(events__detected_at__date=timezone.localdate())
            )
        )
        return Response(RobotSerializer(robots, many=True).data)


class RobotDetailView(APIView):
    permission_classes = [permissions.AllowAny]

    def get(self, request, robot_id):
        ensure_demo_seed()
        robot = Robot.objects.select_related(
            "charging_map", "charging_route", "latest_status"
        ).get(id=robot_id)
        return Response(RobotDetailSerializer(robot, context={"request": request}).data)


def dispatch_robot_command(command: RobotCommand) -> tuple[dict, str]:
    endpoint = settings.ROBOT_CONTROL_ENDPOINTS.get(
        command.robot.code,
        settings.DEFAULT_ROBOT_CONTROL_ENDPOINT,
    )
    if not endpoint:
        return {}, "机器人未配置控制端点"

    payload = {
        "command_id": command.id,
        "robot_code": command.robot.code,
        "action": command.action,
        "payload": command.payload,
    }
    request = Request(
        endpoint,
        data=json.dumps(payload, ensure_ascii=False).encode("utf-8"),
        headers={"Content-Type": "application/json"},
        method="POST",
    )
    try:
        with urlopen(request, timeout=3) as response:
            body = response.read().decode("utf-8")
            response_payload = json.loads(body) if body else {}
            return response_payload, ""
    except HTTPError as exc:
        body = exc.read().decode("utf-8", errors="replace")
        return {}, f"板端返回 HTTP {exc.code}: {body}"
    except (URLError, TimeoutError, json.JSONDecodeError) as exc:
        return {}, str(exc)


class RobotCommandView(APIView):
    ACTION_TO_COMMAND_TYPE = {
        "takeover_enter": "teleop.takeover_enter",
        "takeover_exit": "teleop.takeover_exit",
        "stand_up": "teleop.stand_up",
        "lie_down": "teleop.lie_down",
        "shake_hand": "teleop.shake_hand",
        "two_leg_stand": "teleop.two_leg_stand",
        "speed_micro": "teleop.speed_micro",
        "speed_slow": "teleop.speed_slow",
        "speed_normal": "teleop.speed_normal",
        "speed_fast": "teleop.speed_fast",
        "move_forward": "teleop.move_forward",
        "move_backward": "teleop.move_backward",
        "move_left": "teleop.move_left",
        "move_right": "teleop.move_right",
        "turn_left": "teleop.turn_left",
        "turn_right": "teleop.turn_right",
        "move_velocity": "teleop.move_velocity",
        "move_stop": "teleop.move_stop",
        "passive": "teleop.passive",
        "skill": "teleop.skill",
        "skill_list": "teleop.skill_list",
        "skill_status": "teleop.skill_status",
        "skill_cancel": "teleop.skill_cancel",
        "person_follow_start": "teleop.person_follow_start",
        "person_follow_stop": "teleop.person_follow_stop",
        "person_follow_status": "teleop.person_follow_status",
        "charge_start": "charge.start",
        "charge_stop": "charge.stop",
        "power_mode": "power.mode",
        "motion_start": "motion.start",
        "motion_stop": "motion.stop",
        "audio_volume": "audio.volume",
        "audio_bluetooth": "audio.bluetooth",
    }

    def post(self, request, robot_id):
        ensure_demo_seed()
        robot = Robot.objects.get(id=robot_id)
        serializer = RobotCommandCreateSerializer(data=request.data)
        serializer.is_valid(raise_exception=True)
        action = serializer.validated_data["action"]
        payload = serializer.validated_data.get("payload") or {}
        if action == "play_audio":
            audio_url = str(payload.get("audio_url", "")).strip()
            if not audio_url.startswith(("http://", "https://")):
                return Response(
                    {"detail": "audio_url 必须是机器狗可下载的 HTTP(S) 地址"},
                    status=status.HTTP_400_BAD_REQUEST,
                )
        command_type = self.ACTION_TO_COMMAND_TYPE.get(action)
        if command_type:
            if robot.effective_connection_status() != "online":
                return Response(
                    {"detail": "机器狗 Edge Agent 当前离线，无法远程控制。"},
                    status=status.HTTP_409_CONFLICT,
                )
            with transaction.atomic():
                if action == "power_mode" and payload["mode"] == "cooling_standby":
                    Robot.objects.select_for_update().get(pk=robot.pk)
                    for session in PatrolLoopSession.objects.filter(robot=robot, state__in=PatrolLoopSession.ACTIVE_STATES):
                        PatrolLoopService.stop(session, operator=request.user)
                command = CommandService.create_robot_command(
                    robot=robot,
                    command_type=command_type,
                    payload=payload,
                    operator=request.user if request.user.is_authenticated else None,
                    expiry_seconds=180 if action == "skill" else (90 if action == "audio_bluetooth" else (30 if action in {"charge_start", "charge_stop", "motion_start", "motion_stop", "power_mode"} else 10)),
                )
            return Response(RemoteCommandSerializer(command).data, status=status.HTTP_202_ACCEPTED)

        command = RobotCommand.objects.create(
            robot=robot,
            action=action,
            payload=payload,
        )

        if command.action == "play_audio":
            return Response(RobotCommandSerializer(command).data, status=status.HTTP_201_CREATED)

        response_payload, error_message = dispatch_robot_command(command)
        command.sent_at = timezone.now()
        command.response_payload = response_payload
        command.error_message = error_message
        command.status = "failed" if error_message else "sent"
        command.save(update_fields=["sent_at", "response_payload", "error_message", "status", "updated_at"])
        response_status = status.HTTP_201_CREATED if command.status == "sent" else status.HTTP_502_BAD_GATEWAY
        return Response(RobotCommandSerializer(command).data, status=response_status)


class RobotMcpTeleopView(APIView):
    """Authenticated HTTP API backing the public RoamerX MCP tools."""

    DIRECTION_ACTIONS = {
        "forward": "move_forward",
        "backward": "move_backward",
        "left": "move_left",
        "right": "move_right",
        "turn_left": "turn_left",
        "turn_right": "turn_right",
        "stop": "move_stop",
        "velocity": "move_velocity",
    }
    SPEED_ACTIONS = {
        "micro": "speed_micro",
        "low": "speed_slow",
        "medium": "speed_normal",
        "high": "speed_fast",
    }
    ACTIONS = {
        "stand_up": "stand_up",
        "prone": "lie_down",
        "passive": "passive",
        "motion_start": "motion_start",
        "motion_stop": "motion_stop",
    }
    MCP_VALUE_ALIASES = {
        "direction": {
            "前进": "forward", "前行": "forward", "后退": "backward", "后移": "backward",
            "左移": "left", "右移": "right", "左转": "turn_left", "向左转": "turn_left",
            "右转": "turn_right", "向右转": "turn_right", "停止": "stop", "停下": "stop",
            "速度": "velocity", "速度控制": "velocity",
        },
        "speed": {
            "微速": "micro", "微速档": "micro", "低速": "low", "低速档": "low",
            "中速": "medium", "中速档": "medium", "normal": "medium",
            "高速": "high", "高速档": "high",
        },
        "action": {
            "stand": "stand_up", "起立": "stand_up", "站立": "stand_up",
            "lie_down": "prone", "趴下": "prone", "匍匐": "prone",
            "damping": "passive", "阻尼": "passive", "软急停": "passive",
            "启动运控": "motion_start", "启动运动": "motion_start",
            "停止运控": "motion_stop", "停止运动": "motion_stop",
        },
    }
    PERSON_FOLLOW_COMMANDS = {
        "person-follow-start": "person_follow_start",
        "person-follow-stop": "person_follow_stop",
        "person-follow-status": "person_follow_status",
    }
    CENTER_TARGET = "center"
    PERSON_LABELS = {"person", "human", "人"}

    def post(self, request, robot_id, category):
        ensure_demo_seed()
        robot = get_object_or_404(Robot, id=robot_id)
        data = request.data if isinstance(request.data, dict) else {}
        if category == "skill-status":
            command_id = data.get("command_id")
            command = get_object_or_404(RemoteCommand, id=command_id, robot=robot, command_type="teleop.skill")
            return Response(RemoteCommandSerializer(command).data)
        if category == "person-detection-status":
            state = RobotPersonDetectionState.objects.filter(robot=robot).first()
            if state is None:
                return Response({"robot_id": robot.id, "available": False, "stale": True, "enabled": False, "detections": []})
            stale = _person_detection_is_stale(state)
            return Response({
                "robot_id": robot.id,
                "available": not stale,
                "stale": stale,
                "enabled": state.enabled,
                "frame_width": state.frame_width,
                "frame_height": state.frame_height,
                "detections": [] if stale else state.detections,
            })
        if category == "person-detection":
            enabled = data.get("enabled")
            if not isinstance(enabled, bool):
                return Response({"detail": "enabled 必须是布尔值"}, status=status.HTTP_400_BAD_REQUEST)
            state, _ = RobotPersonDetectionState.objects.get_or_create(robot=robot)
            state.enabled = enabled
            if not enabled:
                state.detections = []
                state.captured_at = timezone.now()
            state.save(update_fields=["enabled", "detections", "captured_at", "updated_at"])
            return Response({"robot_id": robot.id, "enabled": state.enabled})
        if category == "person-follow-start" and data.get("target"):
            target = str(data.get("target") or "").strip().lower()
            if target != self.CENTER_TARGET or str(data.get("track_id") or "").strip():
                return Response(
                    {"detail": "target 仅支持 center，且不能与 track_id 同时使用"},
                    status=status.HTTP_400_BAD_REQUEST,
                )
            track_id = self._center_person_track_id(robot)
            if not track_id:
                return Response(
                    {"detail": "没有可用于跟随的最新人员识别框"},
                    status=status.HTTP_409_CONFLICT,
                )
            data = {**data, "track_id": track_id}
        if robot.effective_connection_status() != "online":
            return Response({"detail": "机器狗 Edge Agent 当前离线，无法远程控制。"}, status=status.HTTP_409_CONFLICT)
        action, command = self._resolve_action(category, data)
        if not action:
            return Response(self._unsupported_parameter_response(category, data), status=status.HTTP_400_BAD_REQUEST)
        command_type = RobotCommandView.ACTION_TO_COMMAND_TYPE[action]
        remote = CommandService.create_robot_command(
            robot=robot,
            command_type=command_type,
            payload={"source": "mcp", **command},
            operator=request.user,
            expiry_seconds=180 if action == "skill" else 30,
        )
        return Response(RemoteCommandSerializer(remote).data, status=status.HTTP_202_ACCEPTED)

    def _resolve_action(self, category, data):
        if category == "direction":
            action = self.DIRECTION_ACTIONS.get(self._canonical_value("direction", data.get("direction")))
            return action, dict(data.get("command") or {})
        if category == "speed":
            return self.SPEED_ACTIONS.get(self._canonical_value("speed", data.get("level"))), {}
        if category == "action":
            return self.ACTIONS.get(self._canonical_value("action", data.get("action"))), {}
        if category == "skill":
            command = {key: data[key] for key in ("preset", "steps", "description") if key in data}
            return "skill", command
        if category == "skill-list":
            return "skill_list", {}
        if category == "skill-cancel":
            return "skill_cancel", {
                "command_id": data.get("command_id"),
            }
        follow_action = self.PERSON_FOLLOW_COMMANDS.get(category)
        if follow_action == "person_follow_start":
            track_id = str(data.get("track_id") or "").strip()
            return (follow_action, {"track_id": track_id}) if track_id else (None, {})
        if follow_action:
            return follow_action, {}
        return None, {}

    @classmethod
    def _canonical_value(cls, category, value):
        raw = str(value or "").strip().lower()
        return cls.MCP_VALUE_ALIASES.get(category, {}).get(raw, raw)

    @classmethod
    def _unsupported_parameter_response(cls, category, data):
        field, supported = {
            "direction": ("direction", sorted(cls.DIRECTION_ACTIONS)),
            "speed": ("level", sorted(cls.SPEED_ACTIONS)),
            "action": ("action", sorted(cls.ACTIONS)),
            "person-follow-start": ("track_id", ["non-empty track_id", "target=center"]),
        }.get(category, ("category", sorted({"direction", "speed", "action", "skill", "skill-list", "skill-cancel", "person-follow-start", "person-follow-stop", "person-follow-status"})))
        return {
            "detail": "不支持的 MCP 工具参数",
            "category": category,
            "parameter": field,
            "received": data.get(field),
            "supported_values": supported,
        }

    @classmethod
    def _center_person_track_id(cls, robot) -> str:
        """Choose the fresh person box closest to the camera-frame center.

        The cloud only resolves the target once.  The Edge Agent follows the
        resulting stable ``track_id`` from its local, high-rate snapshot.
        """
        state = RobotPersonDetectionState.objects.filter(robot=robot, enabled=True).first()
        if state is None or state.frame_width <= 0 or state.frame_height <= 0:
            return ""
        if _person_detection_is_stale(state):
            return ""

        frame_center_x = state.frame_width / 2
        frame_center_y = state.frame_height / 2
        candidates: list[tuple[float, float, float, str]] = []
        for detection in state.detections:
            if not isinstance(detection, dict):
                continue
            if str(detection.get("label") or "").strip().lower() not in cls.PERSON_LABELS:
                continue
            track_id = str(detection.get("track_id") or "").strip()
            bbox = detection.get("bbox")
            if not track_id or not isinstance(bbox, dict):
                continue
            try:
                x = float(bbox.get("x"))
                y = float(bbox.get("y"))
                width = float(bbox.get("width"))
                height = float(bbox.get("height"))
                confidence = float(detection.get("confidence") or 0)
            except (TypeError, ValueError):
                continue
            if width <= 0 or height <= 0:
                continue
            center_distance_squared = (x + width / 2 - frame_center_x) ** 2 + (
                y + height / 2 - frame_center_y
            ) ** 2
            # Stable tie breaks favour a higher-confidence, larger person box.
            candidates.append((center_distance_squared, -confidence, -(width * height), track_id))
        return min(candidates)[-1] if candidates else ""


class RobotChargingDockView(APIView):
    """Persist a robot's dock route and dispatch the two-stage docking task."""

    permission_classes = [permissions.AllowAny]

    def post(self, request, robot_id):
        robot = get_object_or_404(Robot, pk=robot_id)
        map_id = request.data.get("map_id") or robot.charging_map_id
        route_id = request.data.get("route_id") or robot.charging_route_id
        if not map_id or not route_id:
            return Response({"detail": "请先选择充电地图和两点回充路线"}, status=status.HTTP_400_BAD_REQUEST)
        map_data = get_object_or_404(MapData, pk=map_id)
        route = get_object_or_404(PatrolRoute, pk=route_id, robot=robot, map_data=map_data)
        try:
            result = dispatch_docking_task(
                robot=robot,
                operator=request.user if request.user.is_authenticated else None,
                map_data=map_data,
                route=route,
                persist_configuration=True,
            )
        except DockingDispatchError as exc:
            response_status = (
                status.HTTP_400_BAD_REQUEST
                if exc.code in {"DOCK_ROUTE_MISSING", "DOCK_ROUTE_MISMATCH", "DOCK_ROUTE_INVALID"}
                else status.HTTP_409_CONFLICT
            )
            return Response({"detail": str(exc), "code": exc.code}, status=response_status)
        return Response(
            {
                "charging_config": {"map_id": map_data.id, "map_name": map_data.name, "route_id": route.id, "route_name": route.name},
                "execution": TaskExecutionSerializer(result.execution).data,
                "command": RemoteCommandSerializer(result.command).data,
            },
            status=status.HTTP_201_CREATED if result.created else status.HTTP_200_OK,
        )


class RobotRemoteCommandDetailView(APIView):
    def get(self, request, robot_id, command_id):
        command = get_object_or_404(
            RemoteCommand.objects.prefetch_related("events"),
            id=command_id,
            robot_id=robot_id,
        )
        return Response(RemoteCommandSerializer(command).data)


class RobotAudioCommandDetailView(APIView):
    def get(self, request, robot_id, command_id):
        command = get_object_or_404(
            RobotCommand,
            id=command_id,
            robot_id=robot_id,
            action="play_audio",
        )
        return Response(RobotCommandSerializer(command).data)


class RobotAudioRecordingCommandView(APIView):
    MAX_AUDIO_SIZE = 10 * 1024 * 1024
    EXTENSION_BY_TYPE = {
        "audio/webm": ".webm",
        "audio/ogg": ".ogg",
        "audio/mpeg": ".mp3",
        "audio/mp3": ".mp3",
        "audio/wav": ".wav",
        "audio/x-wav": ".wav",
        "audio/mp4": ".m4a",
        "audio/aac": ".aac",
    }
    ALLOWED_EXTENSIONS = {".webm", ".ogg", ".mp3", ".wav", ".m4a", ".aac"}

    def post(self, request, robot_id):
        ensure_demo_seed()
        robot = get_object_or_404(Robot, id=robot_id)
        uploaded_file = request.FILES.get("file")
        if uploaded_file is None:
            return Response({"detail": "录音文件不能为空"}, status=status.HTTP_400_BAD_REQUEST)
        if uploaded_file.size <= 0:
            return Response({"detail": "录音文件为空"}, status=status.HTTP_400_BAD_REQUEST)
        if uploaded_file.size > self.MAX_AUDIO_SIZE:
            return Response({"detail": "录音文件不能超过 10MB"}, status=status.HTTP_400_BAD_REQUEST)

        content_type = (uploaded_file.content_type or "").split(";", 1)[0].lower()
        extension = self.EXTENSION_BY_TYPE.get(content_type)
        if extension is None:
            original_name = uploaded_file.name or ""
            extension = "." + original_name.rsplit(".", 1)[-1].lower() if "." in original_name else ".webm"
        if extension not in self.ALLOWED_EXTENSIONS:
            return Response({"detail": "不支持的录音格式"}, status=status.HTTP_400_BAD_REQUEST)

        title = str(request.data.get("title") or request.data.get("audio_name") or "现场录音").strip()
        if not title:
            return Response({"detail": "录音标题不能为空"}, status=status.HTTP_400_BAD_REQUEST)
        if len(title) > 128:
            return Response({"detail": "录音标题不能超过 128 个字符"}, status=status.HTTP_400_BAD_REQUEST)

        category = None
        category_id = request.data.get("category")
        if category_id not in (None, "", "null"):
            category = get_object_or_404(SpeechCategory, pk=category_id)

        uploaded_file.name = f"recording{extension}"
        recording = RecordedAudio.objects.create(
            title=title,
            category=category,
            file=uploaded_file,
            content_type=content_type,
            file_size=uploaded_file.size,
            created_by=request.user if request.user.is_authenticated else None,
        )
        asr_service.process_recording(recording)
        recording.refresh_from_db()
        recording_data = RecordedAudioSerializer(recording, context={"request": request}).data
        audio_url = recording_data["audio_url"]
        play_now = str(request.data.get("play_now", "true")).strip().lower() not in {"0", "false", "no", "off"}
        command = None
        if play_now:
            command = RobotCommand.objects.create(
                robot=robot,
                action="play_audio",
                payload={
                    "audio_url": audio_url,
                    "audio_name": title,
                    "source": "dashboard_recording",
                    "recording_id": recording.id,
                    "content_type": recording.content_type,
                    "file_size": recording.file_size,
                },
            )
        return Response(
            {
                "audio_url": audio_url,
                "recording": recording_data,
                "command": RobotCommandSerializer(command).data if command else None,
            },
            status=status.HTTP_201_CREATED,
        )


class RobotStreamAudioCommandView(APIView):
    def post(self, request, robot_id):
        robot = get_object_or_404(Robot, id=robot_id)
        enabled = request.data.get("enabled")
        if not isinstance(enabled, bool):
            return Response({"detail": "enabled 必须为布尔值"}, status=status.HTTP_400_BAD_REQUEST)
        command = RobotCommand.objects.create(
            robot=robot,
            action="set_stream_audio",
            payload={"enabled": enabled, "source": "guard_live_audio"},
        )
        return Response(RobotCommandSerializer(command).data, status=status.HTTP_201_CREATED)


class RobotStreamAudioCommandDetailView(APIView):
    def get(self, request, robot_id, command_id):
        command = get_object_or_404(
            RobotCommand,
            id=command_id,
            robot_id=robot_id,
            action="set_stream_audio",
        )
        return Response(RobotCommandSerializer(command).data)


class RecordedAudioListView(APIView):
    def get(self, request):
        recordings = RecordedAudio.objects.select_related("category").all()
        return Response(RecordedAudioSerializer(recordings, many=True, context={"request": request}).data)


class RecordedAudioDetailView(APIView):
    def delete(self, request, pk):
        recording = get_object_or_404(RecordedAudio, pk=pk)
        stored_file = recording.file
        recording.delete()
        if stored_file:
            stored_file.delete(save=False)
        return Response(status=status.HTTP_204_NO_CONTENT)


class RobotRecordedAudioPlayView(APIView):
    def post(self, request, robot_id, recording_id):
        robot = get_object_or_404(Robot, id=robot_id)
        recording = get_object_or_404(RecordedAudio, id=recording_id)
        recording_data = RecordedAudioSerializer(recording, context={"request": request}).data
        command = RobotCommand.objects.create(
            robot=robot,
            action="play_audio",
            payload={
                "audio_url": recording_data["audio_url"],
                "audio_name": recording.title,
                "source": "dashboard_recording_library",
                "recording_id": recording.id,
                "content_type": recording.content_type,
                "file_size": recording.file_size,
            },
        )
        return Response(RobotCommandSerializer(command).data, status=status.HTTP_201_CREATED)


class SpeechTemplateListCreateView(APIView):
    def get(self, request):
        return Response(SpeechTemplateSerializer(SpeechTemplate.objects.all(), many=True).data)

    def post(self, request):
        serializer = SpeechTemplateSerializer(data=request.data)
        serializer.is_valid(raise_exception=True)
        template = serializer.save(created_by=request.user if request.user.is_authenticated else None)
        return Response(SpeechTemplateSerializer(template).data, status=status.HTTP_201_CREATED)


class SpeechTemplateDetailView(APIView):
    def patch(self, request, pk):
        template = get_object_or_404(SpeechTemplate, pk=pk)
        serializer = SpeechTemplateSerializer(template, data=request.data, partial=True)
        serializer.is_valid(raise_exception=True)
        serializer.save()
        return Response(serializer.data)

    def delete(self, request, pk):
        get_object_or_404(SpeechTemplate, pk=pk).delete()
        return Response(status=status.HTTP_204_NO_CONTENT)


class AlertSkillBindingListView(APIView):
    def get(self, request):
        bindings = AlertSkillBinding.objects.select_related("template", "template__category")
        return Response(AlertSkillBindingSerializer(bindings, many=True).data)


class AlertSkillBindingDetailView(APIView):
    def patch(self, request, skill_key):
        binding = get_object_or_404(AlertSkillBinding, skill_key=skill_key)
        serializer = AlertSkillBindingSerializer(binding, data=request.data, partial=True)
        serializer.is_valid(raise_exception=True)
        serializer.save()
        return Response(serializer.data)


class AlertSkillPreviewView(APIView):
    def post(self, request, skill_key):
        serializer = AlertSkillPreviewSerializer(data=request.data)
        serializer.is_valid(raise_exception=True)
        binding = get_object_or_404(
            AlertSkillBinding.objects.select_related("template"),
            skill_key=skill_key,
        )
        if binding.template is None:
            return Response({"detail": "请先为告警技能绑定播报模板"}, status=status.HTTP_400_BAD_REQUEST)

        robot = get_object_or_404(Robot, id=serializer.validated_data["robot_id"])
        if robot.connection_status != "online":
            return Response({"detail": "机器人离线，无法试播"}, status=status.HTTP_409_CONFLICT)

        try:
            saved_path, cache_hit = tts_service.synthesize_speech(binding.template.text)
        except IntegrityError:
            LOGGER.exception("alert skill preview synthesis failed skill=%s robot=%s", skill_key, robot.code)
            return Response({"detail": "试播语音生成失败，请稍后重试"}, status=status.HTTP_502_BAD_GATEWAY)

        command = RobotCommand.objects.create(
            robot=robot,
            action="play_audio",
            payload={
                "audio_url": build_public_media_url(request, saved_path),
                "audio_name": binding.template.name,
                "text": binding.template.text,
                "source": "dashboard_alert_skill_preview",
                "alert_skill": binding.skill_key,
                "dual_output": True,
                "allow_single_fallback": True,
                "content_type": "audio/mpeg",
                "tts_cache_hit": cache_hit,
                "preview": True,
            },
        )
        return Response(
            {
                "skill": AlertSkillBindingSerializer(binding).data,
                "command": RobotCommandSerializer(command).data,
            },
            status=status.HTTP_201_CREATED,
        )


class SpeechCategoryListCreateView(APIView):
    def get(self, request):
        return Response(SpeechCategorySerializer(SpeechCategory.objects.all(), many=True).data)

    def post(self, request):
        serializer = SpeechCategorySerializer(data=request.data)
        serializer.is_valid(raise_exception=True)
        category = serializer.save()
        return Response(SpeechCategorySerializer(category).data, status=status.HTTP_201_CREATED)


class SpeechCategoryDetailView(APIView):
    def patch(self, request, pk):
        category = get_object_or_404(SpeechCategory, pk=pk)
        serializer = SpeechCategorySerializer(category, data=request.data, partial=True)
        serializer.is_valid(raise_exception=True)
        serializer.save()
        return Response(serializer.data)

    def delete(self, request, pk):
        get_object_or_404(SpeechCategory, pk=pk).delete()
        return Response(status=status.HTTP_204_NO_CONTENT)


class SpeechSynthesisView(APIView):
    def post(self, request):
        serializer = SpeechSynthesisSerializer(data=request.data)
        serializer.is_valid(raise_exception=True)
        text = serializer.validated_data["text"]
        try:
            saved_path, cache_hit = tts_service.synthesize_speech(text)
        except Exception:
            LOGGER.exception("speech synthesis failed")
            return Response({"detail": "语音生成失败，请稍后重试"}, status=status.HTTP_502_BAD_GATEWAY)
        return Response({"audio_url": build_public_media_url(request, saved_path), "cache_hit": cache_hit})


class RobotTTSCommandView(APIView):
    def post(self, request, robot_id):
        robot = get_object_or_404(Robot, id=robot_id)
        serializer = SpeechSynthesisSerializer(data=request.data)
        serializer.is_valid(raise_exception=True)
        text = serializer.validated_data["text"]
        audio_name = serializer.validated_data.get("audio_name") or "实时文字喊话"
        try:
            saved_path, cache_hit = tts_service.synthesize_speech(text)
            segments = [
                {"text": segment["text"], "audio_url": build_public_media_url(request, segment["audio_path"])}
                for segment in tts_service.synthesize_segments(text, full_path=saved_path)
            ]
        except Exception:
            LOGGER.exception("robot speech synthesis failed robot=%s", robot.code)
            return Response({"detail": "语音生成失败，请稍后重试"}, status=status.HTTP_502_BAD_GATEWAY)

        audio_url = build_public_media_url(request, saved_path)
        command = RobotCommand.objects.create(
            robot=robot,
            action="play_audio",
            payload={
                "audio_url": audio_url,
                "audio_name": audio_name,
                "text": text,
                "source": "dashboard_tts",
                "output_target": "nx",
                "output_targets": serializer.validated_data.get("output_targets", ["nx"]),
                "segments": segments,
                "resume_policy": "sentence",
                "content_type": "audio/mpeg",
                "tts_cache_hit": cache_hit,
            },
        )
        return Response(
            {"audio_url": audio_url, "cache_hit": cache_hit, "command": RobotCommandSerializer(command).data},
            status=status.HTTP_201_CREATED,
        )


class DeviceCommandPollView(APIView):
    permission_classes = [IsAudioDeviceCredential]

    def get(self, request):
        requested_action = str(request.query_params.get("action") or "").strip()
        if requested_action and requested_action not in {"play_audio", "set_stream_audio"}:
            return Response({"detail": "unsupported command action"}, status=status.HTTP_400_BAD_REQUEST)
        requested_code = (
            request.query_params.get("robot_code")
            or request.headers.get("X-Device-Code")
            or ""
        ).strip()
        credential_robot = getattr(request, "device_robot", None)
        if credential_robot and requested_code and credential_robot.code != requested_code:
            return Response({"detail": "设备凭证与 robot_code 不匹配"}, status=status.HTTP_403_FORBIDDEN)
        robot = credential_robot
        if robot is None:
            if not requested_code:
                return Response({"detail": "robot_code is required"}, status=status.HTTP_400_BAD_REQUEST)
            robot = get_object_or_404(Robot, code=requested_code)

        with transaction.atomic():
            alert_filter = (
                (Q(payload__alert_skill__isnull=False) & ~Q(payload__alert_skill="") & ~Q(payload__alert_skill=None))
                | (Q(payload__source__isnull=False) & Q(payload__source__in=[
                    "vision_bicycle_auto", "patrol_obstacle_speech", "low_battery",
                ]))
            )
            command = None
            if requested_action != "play_audio":
                command = (
                    RobotCommand.objects.select_for_update(skip_locked=True)
                    .filter(robot=robot, action="set_stream_audio", status="queued")
                    .order_by("-created_at")
                    .first()
                )
            if command is None and requested_action != "set_stream_audio":
                command = (
                    RobotCommand.objects.select_for_update(skip_locked=True)
                    .filter(robot=robot, action="play_audio", status="queued")
                    .filter(alert_filter).order_by("created_at").first()
                )
            if command is None and requested_action != "set_stream_audio":
                command = (
                    RobotCommand.objects.select_for_update(skip_locked=True)
                    .filter(
                        robot=robot,
                        action="play_audio",
                        status="queued",
                        payload__blocking_fifo=True,
                    )
                    .order_by("created_at")
                    .first()
                )
            if command is None and requested_action != "set_stream_audio":
                command = (
                    RobotCommand.objects.select_for_update(skip_locked=True)
                    .filter(robot=robot, action="play_audio", status="queued")
                    .order_by("-created_at")
                    .first()
                )
            if command is None:
                return Response(status=status.HTTP_204_NO_CONTENT)
            payload = command.payload or {}
            is_alert = bool(payload.get("alert_skill")) or payload.get("source") in {
                "vision_bicycle_auto", "patrol_obstacle_speech", "low_battery",
            }
            if not is_alert and not bool(payload.get("blocking_fifo")):
                blocking_command_ids = RobotCommand.objects.filter(
                    robot=robot,
                    action=command.action,
                    status="queued",
                    payload__blocking_fifo=True,
                ).values("id")
                RobotCommand.objects.filter(
                    robot=robot,
                    action=command.action,
                    status="queued",
                    created_at__lt=command.created_at,
                ).exclude(id__in=blocking_command_ids).exclude(alert_filter).update(
                    status="superseded",
                    error_message="已被更新的播报替换",
                    updated_at=timezone.now(),
                )
            command.status = "sent"
            command.sent_at = timezone.now()
            command.save(update_fields=["status", "sent_at", "updated_at"])
        return Response(RobotCommandSerializer(command).data)


class DeviceCommandReportView(APIView):
    permission_classes = [IsAudioDeviceCredential]

    def post(self, request, command_id):
        status_value = str(request.data.get("status", "")).strip()
        if status_value not in {"running", "finished", "failed", "superseded"}:
            return Response(
                {"detail": "status must be running, finished, failed, or superseded"},
                status=status.HTTP_400_BAD_REQUEST,
            )
        command = get_object_or_404(
            RobotCommand.objects.select_related("robot"),
            id=command_id,
            action__in=["play_audio", "set_stream_audio"],
        )
        credential_robot = getattr(request, "device_robot", None)
        if credential_robot and credential_robot.id != command.robot_id:
            return Response({"detail": "设备凭证与命令所属机器人不匹配"}, status=status.HTTP_403_FORBIDDEN)

        response_payload = request.data.get("response_payload") or {}
        if not isinstance(response_payload, dict):
            return Response({"detail": "response_payload must be an object"}, status=status.HTTP_400_BAD_REQUEST)
        command.status = status_value
        command.response_payload = response_payload
        command.error_message = str(request.data.get("error_message") or "")
        command.save(update_fields=["status", "response_payload", "error_message", "updated_at"])
        return Response(RobotCommandSerializer(command).data)


class EventListView(APIView):
    def get(self, request):
        ensure_demo_seed()
        queryset = InspectionEvent.objects.select_related("robot").all()
        status_value = request.query_params.get("status")
        if status_value:
            queryset = queryset.filter(status=status_value)
        detected_from = request.query_params.get("detected_from", "").strip()
        detected_to = request.query_params.get("detected_to", "").strip()
        if detected_from:
            detected_from_value = parse_datetime(detected_from)
            if not detected_from_value:
                return Response({"detail": "开始时间参数无效"}, status=status.HTTP_400_BAD_REQUEST)
            if timezone.is_naive(detected_from_value):
                detected_from_value = timezone.make_aware(detected_from_value, timezone.get_current_timezone())
            queryset = queryset.filter(detected_at__gte=detected_from_value)
        if detected_to:
            detected_to_value = parse_datetime(detected_to)
            if not detected_to_value:
                return Response({"detail": "结束时间参数无效"}, status=status.HTTP_400_BAD_REQUEST)
            if timezone.is_naive(detected_to_value):
                detected_to_value = timezone.make_aware(detected_to_value, timezone.get_current_timezone())
            queryset = queryset.filter(detected_at__lte=detected_to_value)
        search_value = request.query_params.get("search", "").strip()
        if search_value:
            queryset = queryset.filter(
                Q(title__icontains=search_value)
                | Q(location__icontains=search_value)
                | Q(event_type__icontains=search_value)
                | Q(description__icontains=search_value)
                | Q(handling_notes__icontains=search_value)
                | Q(robot__name__icontains=search_value)
                | Q(robot__code__icontains=search_value)
            )
        ordering_value = request.query_params.get("ordering", "detected_desc")
        if ordering_value == "risk_desc":
            queryset = queryset.annotate(
                risk_rank=Case(
                    When(risk_level="high", then=3),
                    When(risk_level="medium", then=2),
                    When(risk_level="low", then=1),
                    default=0,
                    output_field=IntegerField(),
                )
            ).order_by("-risk_rank", "-detected_at")
        else:
            ordering_map = {
                "detected_desc": "-detected_at",
                "detected_asc": "detected_at",
                "confidence_desc": "-confidence",
            }
            ordering = ordering_map.get(ordering_value, "-detected_at")
            queryset = queryset.order_by(ordering, "-detected_at")
        try:
            page = max(int(request.query_params.get("page", 1)), 1)
            page_size = min(max(int(request.query_params.get("page_size", 10)), 1), 50)
        except ValueError:
            return Response({"detail": "分页参数无效"}, status=status.HTTP_400_BAD_REQUEST)

        total = queryset.count()
        start = (page - 1) * page_size
        end = start + page_size
        results = EventSerializer(queryset[start:end], many=True, context={"request": request}).data
        return Response(
            {
                "count": total,
                "page": page,
                "page_size": page_size,
                "has_next": end < total,
                "results": results,
            }
        )


def event_stream(request):
    token = request.GET.get("token", "")
    if not token or not Token.objects.filter(key=token).exists():
        return HttpResponseForbidden("invalid token")

    subscriber = event_broker.subscribe()

    def stream():
        try:
            yield from sse_stream(subscriber)
        finally:
            event_broker.unsubscribe(subscriber)

    response = StreamingHttpResponse(stream(), content_type="text/event-stream")
    response["Cache-Control"] = "no-cache"
    response["X-Accel-Buffering"] = "no"
    return response


class EventDetailView(APIView):
    def get(self, request, event_id):
        ensure_demo_seed()
        event = InspectionEvent.objects.select_related("robot").get(id=event_id)
        return Response(EventSerializer(event, context={"request": request}).data)


class EventHandleView(APIView):
    def post(self, request, event_id):
        ensure_demo_seed()
        event = InspectionEvent.objects.get(id=event_id)
        next_status = request.data.get("status", event.status)
        notes = request.data.get("handling_notes", "")
        review_result = request.data.get("review_result", event.review_result)
        if next_status not in dict(InspectionEvent.STATUS_CHOICES):
            return Response({"detail": "事件状态无效"}, status=status.HTTP_400_BAD_REQUEST)
        if review_result not in dict(InspectionEvent.REVIEW_RESULT_CHOICES):
            return Response({"detail": "复核结论无效"}, status=status.HTTP_400_BAD_REQUEST)
        event.status = next_status
        event.handling_notes = notes
        event.review_result = review_result
        event.handled_by = request.user
        event.handled_at = timezone.now()
        event.save(
            update_fields=[
                "status",
                "handling_notes",
                "review_result",
                "handled_by",
                "handled_at",
                "updated_at",
            ]
        )
        serialized = EventSerializer(event, context={"request": request}).data
        event_broker.publish(
            "inspection_event_updated",
            {"event": serialized, "robot": {"id": event.robot_id, "code": event.robot.code}},
        )
        return Response(serialized)


BICYCLE_TEST_MAX_IMAGES = 20
BICYCLE_TEST_MAX_IMAGE_BYTES = 10 * 1024 * 1024
BICYCLE_TEST_IMAGE_TYPES = {"image/jpeg", "image/png", "image/webp"}


def _device_robot_for_bicycle_test(request):
    requested_code = (
        request.query_params.get("robot_code")
        or request.headers.get("X-Device-Code")
        or ""
    ).strip()
    robot = getattr(request, "device_robot", None)
    if robot and requested_code and robot.code != requested_code:
        raise ValidationError("设备凭证与 robot_code 不匹配")
    if robot is not None:
        return robot
    if not requested_code:
        raise ValidationError("robot_code is required")
    return get_object_or_404(Robot, code=requested_code)


class BicycleDetectionTestRunView(APIView):
    permission_classes = [permissions.IsAuthenticated]

    def post(self, request):
        purge_expired_bicycle_detection_tests()
        expire_stalled_bicycle_detection_tests()
        try:
            robot_id = int(request.data.get("robot_id"))
        except (TypeError, ValueError):
            return Response({"detail": "robot_id 必须是有效机器狗编号"}, status=status.HTTP_400_BAD_REQUEST)
        robot = get_object_or_404(Robot, id=robot_id)
        files = request.FILES.getlist("files")
        if not files:
            return Response({"detail": "请选择至少一张图片"}, status=status.HTTP_400_BAD_REQUEST)
        if len(files) > BICYCLE_TEST_MAX_IMAGES:
            return Response({"detail": f"一次最多上传 {BICYCLE_TEST_MAX_IMAGES} 张图片"}, status=status.HTTP_400_BAD_REQUEST)

        from PIL import Image, UnidentifiedImageError

        for uploaded in files:
            if uploaded.size > BICYCLE_TEST_MAX_IMAGE_BYTES:
                return Response({"detail": f"{uploaded.name} 超过 10 MB 限制"}, status=status.HTTP_400_BAD_REQUEST)
            if uploaded.content_type not in BICYCLE_TEST_IMAGE_TYPES:
                return Response({"detail": f"{uploaded.name} 仅支持 JPG、PNG、WebP"}, status=status.HTTP_400_BAD_REQUEST)
            try:
                Image.open(uploaded).verify()
                uploaded.seek(0)
            except (UnidentifiedImageError, OSError):
                return Response({"detail": f"{uploaded.name} 不是有效图片"}, status=status.HTTP_400_BAD_REQUEST)

        with transaction.atomic():
            run = BicycleDetectionTestRun.objects.create(
                robot=robot,
                created_by=request.user,
                expires_at=timezone.now() + timedelta(hours=24),
            )
            for index, uploaded in enumerate(files, start=1):
                BicycleDetectionTestImage.objects.create(
                    run=run,
                    sequence=index,
                    original_name=(uploaded.name or f"image-{index}")[:255],
                    source_file=uploaded,
                )
        run = BicycleDetectionTestRun.objects.select_related("robot").prefetch_related("images").get(id=run.id)
        return Response(
            BicycleDetectionTestRunSerializer(run, context={"request": request}).data,
            status=status.HTTP_201_CREATED,
        )


class BicycleDetectionTestRunDetailView(APIView):
    permission_classes = [permissions.IsAuthenticated]

    def get(self, request, run_id):
        purge_expired_bicycle_detection_tests()
        expire_stalled_bicycle_detection_tests()
        run = get_object_or_404(
            BicycleDetectionTestRun.objects.select_related("robot").prefetch_related("images"), id=run_id
        )
        return Response(BicycleDetectionTestRunSerializer(run, context={"request": request}).data)


class DeviceBicycleDetectionTestPollView(APIView):
    permission_classes = [IsAudioDeviceCredential]

    def get(self, request):
        purge_expired_bicycle_detection_tests()
        expire_stalled_bicycle_detection_tests()
        try:
            robot = _device_robot_for_bicycle_test(request)
        except ValidationError as exc:
            return Response({"detail": str(exc)}, status=status.HTTP_400_BAD_REQUEST)
        now = timezone.now()
        with transaction.atomic():
            image = (
                BicycleDetectionTestImage.objects.select_for_update(skip_locked=True)
                .select_related("run", "run__robot")
                .filter(
                    run__robot=robot,
                    run__status__in=["queued", "running"],
                    run__expires_at__gt=now,
                    status="queued",
                )
                .order_by("run__created_at", "sequence")
                .first()
            )
            if image is None:
                return Response(status=status.HTTP_204_NO_CONTENT)
            image.status = "running"
            image.started_at = now
            image.save(update_fields=["status", "started_at", "updated_at"])
            run = image.run
            if run.status == "queued":
                run.status = "running"
                run.started_at = now
                run.save(update_fields=["status", "started_at", "updated_at"])
        input_path = reverse(
            "device-bicycle-detection-test-input",
            kwargs={"run_id": image.run_id, "image_id": image.id},
        )
        return Response({
            "run_id": str(image.run_id),
            "image_id": str(image.id),
            "original_name": image.original_name,
            "image_url": request.build_absolute_uri(input_path),
            "expires_at": image.run.expires_at,
        })


class DeviceBicycleDetectionTestInputView(APIView):
    permission_classes = [IsAudioDeviceCredential]

    def get(self, request, run_id, image_id):
        try:
            robot = _device_robot_for_bicycle_test(request)
        except ValidationError as exc:
            return Response({"detail": str(exc)}, status=status.HTTP_400_BAD_REQUEST)
        image = get_object_or_404(
            BicycleDetectionTestImage.objects.select_related("run"),
            id=image_id,
            run_id=run_id,
            run__robot=robot,
            status="running",
            run__expires_at__gt=timezone.now(),
        )
        return FileResponse(image.source_file.open("rb"), content_type="application/octet-stream")


class DeviceBicycleDetectionTestReportView(APIView):
    permission_classes = [IsAudioDeviceCredential]

    def post(self, request, run_id, image_id):
        try:
            robot = _device_robot_for_bicycle_test(request)
        except ValidationError as exc:
            return Response({"detail": str(exc)}, status=status.HTTP_400_BAD_REQUEST)
        status_value = str(request.data.get("status") or "").strip()
        if status_value not in {"finished", "failed"}:
            return Response({"detail": "status 必须为 finished 或 failed"}, status=status.HTTP_400_BAD_REQUEST)
        raw_diagnostics = request.data.get("diagnostics") or {}
        if isinstance(raw_diagnostics, str):
            try:
                raw_diagnostics = json.loads(raw_diagnostics)
            except json.JSONDecodeError:
                return Response({"detail": "diagnostics 必须是 JSON 对象"}, status=status.HTTP_400_BAD_REQUEST)
        if not isinstance(raw_diagnostics, dict):
            return Response({"detail": "diagnostics 必须是 JSON 对象"}, status=status.HTTP_400_BAD_REQUEST)
        annotated = request.FILES.get("annotated_image")
        if annotated is not None:
            if annotated.size > BICYCLE_TEST_MAX_IMAGE_BYTES or annotated.content_type not in BICYCLE_TEST_IMAGE_TYPES:
                return Response({"detail": "标注图必须是 10 MB 内的 JPG、PNG 或 WebP"}, status=status.HTTP_400_BAD_REQUEST)
        with transaction.atomic():
            image = get_object_or_404(
                BicycleDetectionTestImage.objects.select_for_update().select_related("run", "run__robot"),
                id=image_id,
                run_id=run_id,
                run__robot=robot,
            )
            # Device retries after a timeout must preserve the first complete
            # diagnostic result and its one-to-one alert association.
            if image.status in {"finished", "failed"}:
                return Response({"ok": True, "alert_event_id": image.alert_event_id, "duplicate": True})
            now = timezone.now()
            image.status = status_value
            image.result_code = str(request.data.get("result_code") or "")[:32]
            image.detected_class = str(request.data.get("detected_class") or "")[:32]
            image.confidence = request.data.get("confidence") or None
            image.bbox = raw_diagnostics.get("bbox") if isinstance(raw_diagnostics.get("bbox"), dict) else {}
            image.bbox_area = raw_diagnostics.get("bbox_area") or None
            image.diagnostics = raw_diagnostics
            image.error_message = str(request.data.get("error_message") or "")
            image.finished_at = now
            if annotated is not None:
                image.annotated_file = annotated
            image.save()

            alert_event, alert_created = create_photo_detection_alert(image) if status_value == "finished" else (None, False)
            run = image.run
            remaining = run.images.filter(status__in=["queued", "running"]).exists()
            if not remaining:
                any_finished = run.images.filter(status="finished").exists()
                run.status = "finished" if any_finished else "failed"
                run.finished_at = now
                run.error_message = "" if any_finished else "所有图片处理失败"
                run.save(update_fields=["status", "finished_at", "error_message", "updated_at"])

        if alert_created:
            event_broker.publish(
                "inspection_event_created",
                {
                    "event": EventSerializer(alert_event, context={"request": request}).data,
                    "robot": {"id": robot.id, "code": robot.code, "name": robot.name},
                },
            )
        return Response({"ok": True, "alert_event_id": alert_event.id if alert_event else None})


class TaskListView(APIView):
    def get(self, request):
        ensure_demo_seed()
        return Response(PatrolTaskSerializer(PatrolTask.objects.select_related("robot").all(), many=True).data)


class TelemetryIngestView(APIView):
    permission_classes = [IsAuthenticatedOrDeviceCredential]

    def post(self, request):
        ensure_demo_seed()
        serializer = TelemetryIngestSerializer(data=request.data)
        serializer.is_valid(raise_exception=True)
        payload = serializer.validated_data
        if hasattr(request, "device_robot") and request.device_robot.code != payload["robot_code"]:
            return Response({"detail": "设备凭证与 robot_code 不匹配"}, status=status.HTTP_403_FORBIDDEN)
        existing_telemetry = RobotTelemetry.objects.filter(sequence_id=payload["sequence_id"]).first()
        if existing_telemetry:
            return Response(
                {
                    "detail": "重复上报已忽略",
                    "robot_id": existing_telemetry.robot_id,
                    "telemetry_id": existing_telemetry.id,
                    "duplicate": True,
                },
                status=status.HTTP_200_OK,
            )

        video = payload.get("video") or {}
        camera_id = video.get("camera_id", "front")
        stream_id = video.get("stream_id") or f"dog_{payload['robot_code']}_{camera_id}"
        robot, _ = Robot.objects.get_or_create(
            code=payload["robot_code"],
            defaults={
                "name": payload.get("robot_name") or payload["robot_code"],
                "location": payload["position"]["name"],
                "area": payload["position"]["name"],
                "camera_id": camera_id,
                "stream_id": stream_id,
            },
        )

        if payload.get("robot_name"):
            robot.name = payload["robot_name"]
        robot.location = payload["position"]["name"]
        robot.area = payload["position"]["name"]
        # 优先写入 Edge BMS 真实电量，避免 bike-bot 遗留配置里的常量 78% 覆盖遥测历史
        _bms_bat = (
            RobotStatusLatest.objects.filter(robot=robot)
            .values_list("battery_percent", flat=True)
            .first()
        )
        _effective_bat = int(_bms_bat) if _bms_bat is not None else payload["power"]["battery_level"]
        robot.battery_level = _effective_bat
        robot.network_strength = payload["network"]["signal_strength"]
        robot.mode = payload["runtime"]["mode"]
        robot.status = payload["runtime"]["status"]
        robot.last_heartbeat_at = payload["reported_at"]
        robot.camera_id = camera_id
        robot.stream_id = stream_id
        robot.play_urls = video.get("play_urls") or robot.play_urls
        # Telemetry, like Edge alerts, registers only bicycle business events.
        # The Edge confirms three consecutive frames first; AlertService adds a
        # durable 10-second merge gate for retries/restarts/alternate ingress.
        bicycle_detections = [d for d in payload.get("detections", []) if is_bicycle_detection(d)]
        robot.save()

        telemetry = RobotTelemetry.objects.create(
            robot=robot,
            sequence_id=payload["sequence_id"],
            position_name=payload["position"]["name"],
            latitude=payload["position"].get("latitude"),
            longitude=payload["position"].get("longitude"),
            heading=payload["motion"].get("heading"),
            speed=payload["motion"].get("speed"),
            battery_level=_effective_bat,
            network_strength=payload["network"]["signal_strength"],
            video=video,
            raw_payload=request.data,
            reported_at=payload["reported_at"],
        )

        frame_width = video.get("frame_width")
        frame_height = video.get("frame_height")
        queued_audio_command_ids = []
        for detection in bicycle_detections:
            event, created = AlertService.ingest_telemetry_bicycle_detection(
                robot,
                detection,
                location=payload["position"]["name"],
                reported_at=payload["reported_at"],
                camera_id=camera_id,
                stream_id=stream_id,
                frame_width=frame_width,
                frame_height=frame_height,
            )
            if not created:
                if detection.get("alert_instance_id"):
                    audio_command = queue_bicycle_departure_speech(request, robot, detection, event)
                    if audio_command:
                        queued_audio_command_ids.append(audio_command.id)
                continue
            event_broker.publish(
                "inspection_event_created",
                {
                    "event": EventSerializer(event).data,
                    "robot": {
                        "id": robot.id,
                        "code": robot.code,
                        "name": robot.name,
                    },
                },
            )
            audio_command = queue_bicycle_departure_speech(request, robot, detection, event)
            if audio_command:
                queued_audio_command_ids.append(audio_command.id)

        return Response(
            {
                "detail": "上报成功",
                "robot_id": robot.id,
                "telemetry_id": telemetry.id,
                "duplicate": False,
                "audio_commands_queued": queued_audio_command_ids,
            },
            status=status.HTTP_201_CREATED,
        )


class DevicePersonDetectionView(APIView):
    permission_classes = [IsAuthenticatedOrDeviceCredential]

    def get(self, request):
        robot_code = str(request.query_params.get("robot_code") or "").strip()
        robot = get_object_or_404(Robot, code=robot_code)
        if hasattr(request, "device_robot") and request.device_robot.id != robot.id:
            return Response({"detail": "设备凭证与 robot_code 不匹配"}, status=status.HTTP_403_FORBIDDEN)
        state = RobotPersonDetectionState.objects.filter(robot=robot).first()
        return Response({"robot_code": robot.code, "enabled": bool(state and state.enabled)})

    def post(self, request):
        serializer = PersonDetectionIngestSerializer(data=request.data)
        serializer.is_valid(raise_exception=True)
        payload = serializer.validated_data
        robot = get_object_or_404(Robot, code=payload["robot_code"])
        if hasattr(request, "device_robot") and request.device_robot.id != robot.id:
            return Response({"detail": "设备凭证与 robot_code 不匹配"}, status=status.HTTP_403_FORBIDDEN)
        fields = {
            "camera_id": payload["camera_id"],
            "frame_width": payload["frame_width"],
            "frame_height": payload["frame_height"],
            "captured_at": payload["captured_at"],
            "detections": payload["detections"],
            "updated_at": timezone.now(),
        }
        # SQLite does not provide row-level locks.  A conditional UPDATE keeps
        # the newest source frame and avoids holding a transaction while the
        # remote-control page polls at high frequency.
        if RobotPersonDetectionState.objects.filter(
            robot=robot,
            captured_at__lte=payload["captured_at"],
        ).update(**fields):
            return Response(
                {"detail": "实时检测帧已更新", "count": len(payload["detections"]), "accepted": True},
                status=status.HTTP_200_OK,
            )

        if RobotPersonDetectionState.objects.filter(robot=robot).exists():
            return Response(
                {
                    "detail": "已忽略乱序的旧检测帧",
                    "count": 0,
                    "accepted": False,
                },
                status=status.HTTP_200_OK,
            )

        try:
            RobotPersonDetectionState.objects.create(robot=robot, **fields)
        except Exception:
            # A concurrent first frame may have created the state.  Retry the
            # same conditional update, which still rejects an older frame.
            if not RobotPersonDetectionState.objects.filter(
                robot=robot,
                captured_at__lte=payload["captured_at"],
            ).update(**fields):
                return Response(
                    {"detail": "已忽略乱序的旧检测帧", "count": 0, "accepted": False},
                    status=status.HTTP_200_OK,
                )
        return Response(
            {"detail": "实时检测帧已更新", "count": len(payload["detections"]), "accepted": True},
            status=status.HTTP_200_OK,
        )


class RobotPersonDetectionView(APIView):
    def get(self, request, robot_id):
        robot = get_object_or_404(Robot, pk=robot_id)
        state = RobotPersonDetectionState.objects.filter(robot=robot).first()
        if state is None:
            return Response(
                {
                    "robot_id": robot.id,
                    "camera_id": robot.camera_id,
                    "available": False,
                    "stale": True,
                    "enabled": False,
                    "detections": [],
                }
            )
        stale = _person_detection_is_stale(state)
        return Response(
            {
                "robot_id": robot.id,
                "camera_id": state.camera_id,
                "available": not stale,
                "stale": stale,
                "enabled": state.enabled,
                "frame_width": state.frame_width,
                "frame_height": state.frame_height,
                "captured_at": state.captured_at,
                "received_at": state.updated_at,
                "detections": [] if stale else state.detections,
            }
        )

    def post(self, request, robot_id):
        robot = get_object_or_404(Robot, pk=robot_id)
        enabled = request.data.get("enabled")
        if not isinstance(enabled, bool):
            return Response({"detail": "enabled 必须是布尔值"}, status=status.HTTP_400_BAD_REQUEST)
        state, _ = RobotPersonDetectionState.objects.get_or_create(robot=robot)
        state.enabled = enabled
        if not enabled:
            state.detections = []
            state.captured_at = timezone.now()
        state.save(update_fields=["enabled", "detections", "captured_at", "updated_at"])
        return Response({"robot_id": robot.id, "enabled": state.enabled})


def _validate_camera_settings(data):
    def boolean(key, default):
        value = data.get(key, default)
        if not isinstance(value, bool):
            raise ValueError(f"{key} 必须是布尔值")
        return value

    def integer(key, default):
        value = data.get(key, default)
        if value is None or value == "":
            return default
        try:
            return int(value)
        except (TypeError, ValueError) as exc:
            raise ValueError(f"{key} 必须是整数") from exc

    settings = {
        "enabled": boolean("enabled", True),
        "source_rtsp": str(data.get("source_rtsp", "") or "").strip(),
        "width": integer("width", 0),
        "height": integer("height", 0),
        "fps": integer("fps", 0),
    }
    model = data.get("model")
    if isinstance(model, str) and model.strip():
        settings["model"] = model.strip()
    capabilities = data.get("capabilities")
    if isinstance(capabilities, dict):
        settings["capabilities"] = capabilities
    return settings


def _validate_realsense_settings(data):
    from .sensor_settings import validate_sensor_parameters
    def boolean(key, default):
        value = data.get(key, default)
        if not isinstance(value, bool):
            raise ValueError(f"{key} 必须是布尔值")
        return value

    def integer(key, default):
        value = data.get(key, default)
        if value is None or value == "":
            return default
        try:
            return int(value)
        except (TypeError, ValueError) as exc:
            raise ValueError(f"{key} 必须是整数") from exc

    settings = {
        "enabled": boolean("enabled", True),
        "depth": boolean("depth", True),
        "color": boolean("color", True),
        "infra": boolean("infra", True),
        "aligned_depth": boolean("aligned_depth", True),
        "pointcloud": boolean("pointcloud", True),
        "width": integer("width", 0),
        "height": integer("height", 0),
        "fps": integer("fps", 0),
        "emitter": boolean("emitter", True),
    }
    settings["parameters"] = validate_sensor_parameters(data.get("parameters", {}), "realsense")
    model = data.get("model")
    if isinstance(model, str) and model.strip():
        settings["model"] = model.strip()
    capabilities = data.get("capabilities")
    if isinstance(capabilities, dict):
        settings["capabilities"] = capabilities
    return settings


def _dispatch_settings_command(robot, command_type, settings, request):
    if request.data.get("persist_only") is True or robot.effective_connection_status() != "online":
        return None
    return CommandService.create_robot_command(
        robot=robot,
        command_type=command_type,
        payload=settings,
        operator=request.user if request.user.is_authenticated else None,
        expiry_seconds=120,
    )


class RobotCameraSettingsView(APIView):
    def get(self, request, robot_id):
        robot = get_object_or_404(Robot, pk=robot_id)
        return Response({"robot_id": robot.id, "settings": robot.camera_settings or {}})

    def post(self, request, robot_id):
        robot = get_object_or_404(Robot, pk=robot_id)
        try:
            settings = _validate_camera_settings(request.data or {})
        except ValueError as exc:
            return Response({"detail": str(exc)}, status=status.HTTP_400_BAD_REQUEST)
        robot.camera_settings = settings
        robot.save(update_fields=["camera_settings", "updated_at"])
        command = _dispatch_settings_command(robot, "camera.config", settings, request)
        return Response({"robot_id": robot.id, "settings": settings, "dispatched": bool(command),
                         "command_id": str(command.id) if command else None})


class RobotRealsenseSettingsView(APIView):
    def get(self, request, robot_id):
        robot = get_object_or_404(Robot, pk=robot_id)
        return Response({"robot_id": robot.id, "settings": robot.realsense_settings or {}})

    def post(self, request, robot_id):
        robot = get_object_or_404(Robot, pk=robot_id)
        try:
            settings = _validate_realsense_settings(request.data or {})
        except ValueError as exc:
            return Response({"detail": str(exc)}, status=status.HTTP_400_BAD_REQUEST)
        robot.realsense_settings = settings
        robot.save(update_fields=["realsense_settings", "updated_at"])
        command = _dispatch_settings_command(robot, "realsense.config", settings, request)
        return Response({"robot_id": robot.id, "settings": settings, "dispatched": bool(command),
                         "command_id": str(command.id) if command else None})


def _dispatch_capabilities_command(robot, command_type, request):
    if robot.effective_connection_status() != "online":
        return None
    return CommandService.create_robot_command(
        robot=robot,
        command_type=command_type,
        payload={},
        operator=request.user if request.user.is_authenticated else None,
        expiry_seconds=300,
    )


class RobotCameraCapabilitiesView(APIView):
    def post(self, request, robot_id):
        robot = get_object_or_404(Robot, pk=robot_id)
        command = _dispatch_capabilities_command(robot, "camera.capabilities", request)
        if command is None:
            return Response(
                {"detail": "机器狗 Edge Agent 当前离线，无法查询能力"},
                status=status.HTTP_409_CONFLICT,
            )
        return Response({"robot_id": robot.id, "command_id": str(command.id)}, status=status.HTTP_202_ACCEPTED)


class RobotRealsenseCapabilitiesView(APIView):
    def post(self, request, robot_id):
        robot = get_object_or_404(Robot, pk=robot_id)
        command = _dispatch_capabilities_command(robot, "realsense.capabilities", request)
        if command is None:
            return Response(
                {"detail": "机器狗 Edge Agent 当前离线，无法查询能力"},
                status=status.HTTP_409_CONFLICT,
            )
        return Response({"robot_id": robot.id, "command_id": str(command.id)}, status=status.HTTP_202_ACCEPTED)


class MediaUploadView(APIView):
    permission_classes = [IsAuthenticatedOrDeviceCredential]

    def post(self, request):
        serializer = MediaUploadSerializer(data=request.data)
        serializer.is_valid(raise_exception=True)
        payload = serializer.validated_data
        if hasattr(request, "device_robot") and request.device_robot.code != payload["robot_code"]:
            return Response({"detail": "设备凭证与 robot_code 不匹配"}, status=status.HTTP_403_FORBIDDEN)
        robot, _ = Robot.objects.get_or_create(
            code=payload["robot_code"],
            defaults={
                "name": payload["robot_code"],
                "location": "未知区域",
                "area": "未知区域",
            },
        )

        uploaded_file = payload["file"]
        expected_sha256 = payload.get("sha256") or ""
        if expected_sha256:
            digest = hashlib.sha256()
            for chunk in uploaded_file.chunks():
                digest.update(chunk)
            uploaded_file.seek(0)
            actual_sha256 = digest.hexdigest()
            if actual_sha256.lower() != expected_sha256.lower():
                return Response({"detail": "文件 sha256 校验失败"}, status=status.HTTP_400_BAD_REQUEST)
        else:
            actual_sha256 = ""

        event_id = payload.get("event_id")
        if event_id and payload["media_type"] == "snapshot":
            existing_asset = MediaAsset.objects.filter(
                robot=robot,
                media_type="snapshot",
                event_id=event_id,
            ).order_by("created_at").first()
            if existing_asset is not None:
                event = InspectionEvent.objects.filter(robot=robot, event_id=event_id).first()
                if event is not None and event.snapshot_asset_id is None:
                    event.snapshot_asset = existing_asset
                    event.snapshot_url = existing_asset.url
                    event.save(update_fields=["snapshot_asset", "snapshot_url", "updated_at"])
                    event_broker.publish(
                        "inspection_event_updated",
                        {"event": EventSerializer(event, context={"request": request}).data},
                    )
                return Response(
                    {
                        "media_id": str(existing_asset.media_id),
                        "url": existing_asset.url,
                        "asset": MediaAssetSerializer(existing_asset).data,
                        "already_exists": True,
                    },
                    status=status.HTTP_200_OK,
                )

        asset = MediaAsset.objects.create(
            robot=robot,
            media_type=payload["media_type"],
            camera_id=payload.get("camera_id", ""),
            sequence_id=payload.get("sequence_id", ""),
            event_time=payload.get("event_time"),
            file=uploaded_file,
            sha256=actual_sha256,
            file_size=uploaded_file.size,
            event_id=payload.get("event_id"),
            task_execution_id=payload.get("task_execution_id"),
            content_type=getattr(uploaded_file, "content_type", "") or "",
        )
        media_url = settings.MEDIA_URL if settings.MEDIA_URL.startswith("/") else f"/{settings.MEDIA_URL}"
        media_path = f"{media_url.rstrip('/')}/{asset.file.name}"
        public_base_url = getattr(settings, "PUBLIC_BASE_URL", "")
        asset.url = f"{public_base_url}{media_path}" if public_base_url else request.build_absolute_uri(media_path)
        asset.save(update_fields=["url", "updated_at"])
        linked_event = None
        if event_id and payload["media_type"] == "snapshot":
            linked_event = InspectionEvent.objects.filter(robot=robot, event_id=event_id).first()
            if linked_event is not None and linked_event.snapshot_asset_id is None:
                linked_event.snapshot_asset = asset
                linked_event.snapshot_url = asset.url
                linked_event.save(update_fields=["snapshot_asset", "snapshot_url", "updated_at"])
                event_broker.publish(
                    "inspection_event_updated",
                    {"event": EventSerializer(linked_event, context={"request": request}).data},
                )
        return Response(
            {"media_id": str(asset.media_id), "url": asset.url, "asset": MediaAssetSerializer(asset).data},
            status=status.HTTP_201_CREATED,
        )


@api_view(["GET"])
@permission_classes([permissions.AllowAny])
def health_check(_request):
    return Response({"status": "ok", "timestamp": timezone.now()})


class MapDataListView(APIView):
    """地图列表视图"""
    permission_classes = [permissions.AllowAny]

    def get(self, request):
        maps = MapData.objects.select_related("robot", "parent_map").all()
        serializer_class = MapDataSummarySerializer if request.query_params.get("view") == "summary" else MapDataSerializer
        serializer = serializer_class(maps, many=True, context={"request": request})
        return Response(serializer.data)

    def post(self, request):
        serializer = MapDataSerializer(data=request.data)
        serializer.is_valid(raise_exception=True)
        serializer.save()
        return Response(serializer.data, status=status.HTTP_201_CREATED)


class MapSetListView(APIView):
    permission_classes = [permissions.AllowAny]

    def get(self, request):
        if request.query_params.get("view") == "summary":
            members = MapSetMember.objects.only("map_set_id", "submap_id", "sequence").order_by("sequence")
            map_sets = MapSet.objects.select_related("robot").annotate(member_count=Count("members")).prefetch_related(
                Prefetch("members", queryset=members)
            )
            return Response(MapSetSummarySerializer(map_sets, many=True, context={"request": request}).data)
        map_sets = MapSet.objects.select_related("robot").prefetch_related("members__map_data")
        return Response(MapSetSerializer(map_sets, many=True, context={"request": request}).data)


class MapDataDetailView(APIView):
    """地图详情视图"""
    permission_classes = [permissions.AllowAny]

    def get(self, request, pk):
        try:
            map_data = MapData.objects.get(pk=pk)
            serializer = MapDataSerializer(map_data, context={"request": request})
            return Response(serializer.data)
        except MapData.DoesNotExist:
            return Response({"detail": "地图不存在"}, status=status.HTTP_404_NOT_FOUND)

    def put(self, request, pk):
        try:
            map_data = MapData.objects.get(pk=pk)
            serializer = MapDataSerializer(map_data, data=request.data, partial=True)
            serializer.is_valid(raise_exception=True)
            serializer.save()
            return Response(serializer.data)
        except MapData.DoesNotExist:
            return Response({"detail": "地图不存在"}, status=status.HTTP_404_NOT_FOUND)

    def delete(self, request, pk):
        try:
            map_data = MapData.objects.get(pk=pk)
            if request_force_delete(request):
                result = _force_delete_map(map_data)
                return Response(
                    {
                        "detail": "地图及关联数据已强制删除。",
                        **result,
                    },
                    status=status.HTTP_200_OK,
                )
            if map_data.active:
                return Response(
                    {"detail": "当前活动地图不能删除，请先切换活动地图后再删除。"},
                    status=status.HTTP_409_CONFLICT,
                )
            references = _map_references(map_data)
            blocking = {name: count for name, count in references.items() if count}
            if blocking:
                detail = "地图已被引用，不能删除：" + "，".join(
                    f"{name} {count} 个" for name, count in blocking.items()
                )
                return Response({"detail": detail, "references": blocking}, status=status.HTTP_409_CONFLICT)
            files = [
                map_data.pgm_file,
                map_data.yaml_file,
                map_data.thumbnail,
                map_data.trajectory_file,
                map_data.mapping_trace,
                map_data.package_file,
            ]
            map_data.delete()
            for file_field in files:
                if file_field:
                    file_field.delete(save=False)
            return Response(status=status.HTTP_204_NO_CONTENT)
        except MapData.DoesNotExist:
            return Response({"detail": "地图不存在"}, status=status.HTTP_404_NOT_FOUND)
        except ProtectedError as exc:
            return Response(
                {"detail": str(exc.args[0]) if exc.args else "地图已被巡检任务或历史记录引用，不能删除。"},
                status=status.HTTP_409_CONFLICT,
            )


class MapDataDownloadView(APIView):
    """地图下载视图"""
    permission_classes = [permissions.AllowAny]

    def get(self, request, pk):
        try:
            map_data = MapData.objects.get(pk=pk)
            if map_data.package_file:
                response = FileResponse(map_data.package_file.open("rb"), content_type="application/zip")
                response["Content-Disposition"] = f'attachment; filename="{map_data.name}.zip"'
                return response
            import io
            import zipfile
            from django.http import HttpResponse

            zip_buffer = io.BytesIO()
            with zipfile.ZipFile(zip_buffer, 'w', zipfile.ZIP_DEFLATED) as zip_file:
                if map_data.pgm_file:
                    zip_file.write(map_data.pgm_file.path, 'map.pgm')
                if map_data.yaml_file:
                    zip_file.write(map_data.yaml_file.path, 'map.yaml')
                if map_data.thumbnail:
                    zip_file.write(map_data.thumbnail.path, 'preview.png')
                if map_data.trajectory_file:
                    zip_file.write(map_data.trajectory_file.path, 'map.txt')
                if map_data.mapping_trace:
                    zip_file.write(map_data.mapping_trace.path, 'mapping_trace.json')

            zip_buffer.seek(0)
            response = HttpResponse(zip_buffer, content_type='application/zip')
            response['Content-Disposition'] = f'attachment; filename={map_data.name}.zip'
            return response
        except MapData.DoesNotExist:
            return Response({"detail": "地图不存在"}, status=status.HTTP_404_NOT_FOUND)


class MapDataSetActiveView(APIView):
    """设为活动地图视图"""
    permission_classes = [permissions.AllowAny]

    def post(self, request, pk):
        try:
            map_data = MapData.objects.select_related("robot").get(pk=pk)
            MapData.objects.filter(robot=map_data.robot, active=True).update(active=False)
            map_data.active = True
            map_data.save(update_fields=["active", "updated_at"])
            command = None
            if map_data.robot:
                command = CommandService.create_robot_command(
                    robot=map_data.robot,
                    command_type="map.activate",
                    payload=_map_activation_payload(map_data, request),
                    operator=request.user if request.user.is_authenticated else None,
                    expiry_seconds=120,
                    trace_id=_request_trace_id(request),
                )
            serializer = MapDataSerializer(map_data, context={"request": request})
            data = serializer.data
            data["activation_command"] = RemoteCommandSerializer(command).data if command else None
            data["detail"] = (
                "活动地图已切换，并已向机器狗下发地图切换命令。"
                if command
                else "活动地图已切换；该地图未绑定机器人，未下发设备命令。"
            )
            return Response(data)
        except MapData.DoesNotExist:
            return Response({"detail": "地图不存在"}, status=status.HTTP_404_NOT_FOUND)


class MapDataLoopReviewView(APIView):
    """Audit Scan-Context candidates without changing the source map."""
    permission_classes = [permissions.AllowAny]

    def get(self, request, pk):
        map_data = get_object_or_404(MapData, pk=pk)
        if not map_data.package_file:
            return Response({"detail": "地图没有完整 ZIP 包，无法审核离线回环"}, status=status.HTTP_409_CONFLICT)
        raw = {key: request.query_params.get(key) for key in normalize_thresholds({}) if request.query_params.get(key) is not None}
        try:
            review = audit_map_package(map_data.package_file.path, raw)
        except LoopReviewError as exc:
            return Response({"detail": str(exc)}, status=status.HTTP_400_BAD_REQUEST)
        review.update(map_id=map_data.id, map_name=map_data.name, robot_id=map_data.robot_id)
        return Response(review)


class MapDataLoopOptimizeView(APIView):
    """Queue a confirmed offline loop optimization that creates a new revision."""
    permission_classes = [permissions.AllowAny]

    def post(self, request, pk):
        source = get_object_or_404(MapData.objects.select_related("robot"), pk=pk)
        if not source.robot:
            return Response({"detail": "地图未关联机器狗"}, status=status.HTTP_409_CONFLICT)
        if not source.package_file:
            return Response({"detail": "地图没有完整 ZIP 包，不能执行离线优化"}, status=status.HTTP_409_CONFLICT)
        if TaskExecution.objects.filter(robot=source.robot, state__in=TaskExecution.ACTIVE_STATES).exists():
            return Response({"detail": "机器人正在执行任务，不能离线优化地图"}, status=status.HTTP_409_CONFLICT)
        try:
            thresholds = normalize_thresholds(request.data.get("thresholds"))
            review = audit_map_package(source.package_file.path, thresholds)
        except LoopReviewError as exc:
            return Response({"detail": str(exc)}, status=status.HTTP_400_BAD_REQUEST)
        requested = request.data.get("selected_candidate_ids")
        if not isinstance(requested, list) or not requested:
            return Response({"detail": "请至少选择一个通过阈值审核的回环"}, status=status.HTTP_400_BAD_REQUEST)
        selected_ids = list(dict.fromkeys(str(item) for item in requested))
        eligible = {item["candidate_id"]: item for item in review["candidates"] if item["eligible"]}
        invalid = [item for item in selected_ids if item not in eligible]
        if invalid:
            return Response(
                {"detail": "存在未通过阈值审核的候选", "invalid_candidate_ids": invalid},
                status=status.HTTP_400_BAD_REQUEST,
            )
        if len(selected_ids) > int(thresholds["max_selected_loops"]):
            return Response({"detail": "选择的回环数量超过审核上限"}, status=status.HTTP_400_BAD_REQUEST)
        payload = _map_activation_payload(source, request)
        payload.update({
            "source_map_id": str(source.id),
            "source_map_name": source.name,
            "output_map_name": str(request.data.get("name") or f"{source.name}-回环优化").strip()[:128],
            "thresholds": thresholds,
            "selected_candidates": [eligible[item] for item in selected_ids],
            "activate_after_upload": bool(request.data.get("activate_after_upload", False)),
            "review_confirmed_at": timezone.now().isoformat(),
        })
        command = CommandService.create_robot_command(
            robot=source.robot,
            command_type="map.optimize",
            payload=payload,
            operator=request.user if request.user.is_authenticated else None,
            expiry_seconds=3600,
        )
        return Response({
            "detail": "离线回环优化命令已下发；源地图保持不变，成功后会上传为新地图版本。",
            "review": {key: value for key, value in review.items() if key != "candidates"},
            "selected_candidate_ids": selected_ids,
            "command": RemoteCommandSerializer(command).data,
        }, status=status.HTTP_202_ACCEPTED)


class MapDataManualCleanView(APIView):
    """Create and immediately activate a manually cleaned map revision."""
    permission_classes = [permissions.AllowAny]

    def post(self, request, pk):
        source = get_object_or_404(MapData.objects.select_related("robot"), pk=pk)
        if not source.robot:
            return Response({"detail": "地图未关联机器狗"}, status=status.HTTP_409_CONFLICT)
        if MapSetMember.objects.filter(map_data=source).exists():
            return Response({"detail": "地图集子图暂不支持单独人工擦除"}, status=status.HTTP_409_CONFLICT)
        if TaskExecution.objects.filter(robot=source.robot, state__in=TaskExecution.ACTIVE_STATES).exists():
            return Response({"detail": "机器人正在执行任务，不能切换地图"}, status=status.HTTP_409_CONFLICT)

        try:
            pgm_content, preview_content, erased_cells, strokes = _render_manual_cleanup(
                source,
                request.data.get("strokes"),
            )
        except (TypeError, ValueError) as exc:
            return Response({"detail": str(exc)}, status=status.HTTP_400_BAD_REQUEST)

        source_description = _parse_map_description(source)
        base_map_id = source.edit_metadata.get("base_map_id") if isinstance(source.edit_metadata, dict) else None
        base_map_id = base_map_id or source.id
        source_map_dir = str(source_description.get("source_map_dir") or "")
        if not source_map_dir and source.name:
            source_map_dir = f"/home/dogrobot/runtime/nx-edge/data/jszr/map/{source.name}"
        edit_metadata = {
            "mode": "manual_cleanup",
            "base_map_id": base_map_id,
            "parent_map_id": source.id,
            "erased_cells": erased_cells,
            "strokes": strokes,
            "created_at": timezone.now().isoformat(),
        }
        description = {
            "source": "manual_cleanup",
            "source_map_dir": source_map_dir,
            "parent_map_id": source.id,
            "base_map_id": base_map_id,
            "route_hint": source_description.get("route_hint", ""),
        }
        name = str(request.data.get("name") or "").strip()
        if not name:
            name = f"{source.name}-人工清理-{timezone.localtime():%m%d-%H%M}"
        if len(name) > 128:
            return Response({"detail": "地图名称不能超过 128 个字符"}, status=status.HTTP_400_BAD_REQUEST)

        cleaned = None
        try:
            with transaction.atomic():
                cleaned = MapData.objects.create(
                    name=name,
                    robot=source.robot,
                    resolution=source.resolution,
                    width=source.width,
                    height=source.height,
                    origin=source.origin,
                    description=json.dumps(description, ensure_ascii=False),
                    parent_map=source,
                    edit_metadata=edit_metadata,
                )
                cleaned.pgm_file.save(f"{cleaned.id}_map.pgm", ContentFile(pgm_content), save=False)
                with source.yaml_file.open("rb") as yaml_stream:
                    cleaned.yaml_file.save(f"{cleaned.id}_map.yaml", ContentFile(yaml_stream.read()), save=False)
                if source.trajectory_file:
                    with source.trajectory_file.open("rb") as trace_stream:
                        cleaned.trajectory_file.save(f"{cleaned.id}_map.txt", ContentFile(trace_stream.read()), save=False)
                if source.mapping_trace:
                    with source.mapping_trace.open("rb") as trace_stream:
                        cleaned.mapping_trace.save(f"{cleaned.id}_mapping_trace.json", ContentFile(trace_stream.read()), save=False)
                cleaned.thumbnail.save(f"{cleaned.id}_preview.png", ContentFile(preview_content), save=False)
                cleaned.active = True
                cleaned.save()
                _inherit_confidence_layer(source, cleaned)

                MapData.objects.filter(robot=source.robot, active=True).exclude(pk=cleaned.pk).update(active=False)
                migrated = {
                    "routes": PatrolRoute.objects.filter(map_data=source).update(map_data=cleaned),
                    "zones": Zone.objects.filter(map_data=source).update(map_data=cleaned),
                    "schedules": PatrolSchedule.objects.filter(map_data=source).update(map_data=cleaned),
                }
                command = CommandService.create_robot_command(
                    robot=source.robot,
                    command_type="map.activate",
                    payload=_map_activation_payload(cleaned, request),
                    operator=request.user if request.user.is_authenticated else None,
                    expiry_seconds=300,
                )
        except Exception:
            if cleaned:
                for field in (
                    cleaned.pgm_file,
                    cleaned.yaml_file,
                    cleaned.thumbnail,
                    cleaned.trajectory_file,
                    cleaned.mapping_trace,
                    cleaned.package_file,
                ):
                    if field:
                        field.delete(save=False)
            raise

        data = MapDataSerializer(cleaned, context={"request": request}).data
        data["activation_command"] = RemoteCommandSerializer(command).data
        data["migrated_references"] = migrated
        data["detail"] = "人工清理版已保存并下发机器狗，正在同步清理 PGM 与 PCD。"
        return Response(data, status=status.HTTP_201_CREATED)


class MapDataGridQualityView(APIView):
    """Connected-component quality report for a 2D navigation grid."""

    permission_classes = [permissions.AllowAny]

    def get(self, request, pk):
        map_data = get_object_or_404(MapData.objects.select_related("parent_map"), pk=pk)
        try:
            payload = grid_quality(map_data)
        except (OSError, ValueError) as exc:
            return Response({"detail": str(exc)}, status=status.HTTP_400_BAD_REQUEST)
        return Response(payload)


class MapDataDenoisePreviewView(APIView):
    """Compute a denoised grid and point cloud without persisting anything."""

    permission_classes = [permissions.AllowAny]

    def post(self, request, pk):
        source = get_object_or_404(MapData.objects.select_related("robot"), pk=pk)
        try:
            result = denoise_package(source, request.data or {})
        except (OSError, ValueError, zipfile.BadZipFile) as exc:
            return Response({"detail": str(exc)}, status=status.HTTP_400_BAD_REQUEST)
        return Response(preview_payload(result))


class MapDataDenoiseView(APIView):
    """Create a derived, inactive map from a grid/point-cloud denoise pass."""

    permission_classes = [permissions.AllowAny]

    def post(self, request, pk):
        source = get_object_or_404(MapData.objects.select_related("robot"), pk=pk)
        if not source.robot:
            return Response({"detail": "地图未关联机器狗"}, status=status.HTTP_409_CONFLICT)
        if MapSetMember.objects.filter(map_data=source).exists():
            return Response({"detail": "地图集子图暂不支持降噪"}, status=status.HTTP_409_CONFLICT)
        if TaskExecution.objects.filter(robot=source.robot, state__in=TaskExecution.ACTIVE_STATES).exists():
            return Response({"detail": "机器人正在执行任务，不能生成地图版本"}, status=status.HTTP_409_CONFLICT)
        if not source.package_file:
            return Response(
                {"detail": "地图没有完整地图包（含 map.pcd），无法降噪"},
                status=status.HTTP_409_CONFLICT,
            )
        try:
            result = denoise_package(source, request.data or {})
        except (OSError, ValueError, zipfile.BadZipFile) as exc:
            return Response({"detail": str(exc)}, status=status.HTTP_400_BAD_REQUEST)

        name = str(request.data.get("name") or "").strip()
        if not name:
            name = f"{source.name}-降噪-{timezone.localtime():%m%d-%H%M}"
        if len(name) > 128:
            return Response({"detail": "地图名称不能超过 128 个字符"}, status=status.HTTP_400_BAD_REQUEST)

        source_description = _parse_map_description(source)
        source_map_dir = str(source_description.get("source_map_dir") or "")
        if not source_map_dir and source.name:
            source_map_dir = f"/home/dogrobot/runtime/nx-edge/data/jszr/map/{source.name}"
        base_map_id = source.edit_metadata.get("base_map_id") if isinstance(source.edit_metadata, dict) else None
        base_map_id = base_map_id or source.id
        cleaning = result["manifest"]["cleaning"]
        description = {
            "source": "grid_denoise",
            "source_map_dir": source_map_dir,
            "parent_map_id": source.id,
            "base_map_id": base_map_id,
            "route_hint": source_description.get("route_hint", ""),
            "map_version": source_description.get("map_version", ""),
            "coordinate_mode": source.coordinate_mode or source_description.get("coordinate_mode", ""),
            "scene_scope": source.scene_scope or source_description.get("scene_scope", ""),
            "localization_mode": source.localization_mode or source_description.get("localization_mode", ""),
            "origin_status": source.origin_status or source_description.get("origin_status", ""),
            "gnss_origin_yaml": source_description.get("gnss_origin_yaml", ""),
            "map_manifest": result["manifest"],
            "files": result["member_names"],
            "mapping_metrics": {
                "keyframe_count": (source.mapping_metrics or {}).get("keyframe_count"),
                "trajectory_m": (source.mapping_metrics or {}).get("trajectory_m"),
                **cleaning,
            },
        }
        edit_metadata = {
            "mode": "grid_denoise",
            "parent_map_id": source.id,
            "base_map_id": base_map_id,
            "params": result["params"],
            "cleaning": cleaning,
            "created_at": timezone.now().isoformat(),
        }
        derived = None
        try:
            with transaction.atomic():
                derived = MapData.objects.create(
                    name=name,
                    robot=source.robot,
                    resolution=source.resolution,
                    width=source.width,
                    height=source.height,
                    origin=source.origin,
                    description=json.dumps(description, ensure_ascii=False),
                    coordinate_mode=source.coordinate_mode,
                    scene_scope=source.scene_scope,
                    localization_mode=source.localization_mode,
                    origin_status=source.origin_status,
                    map_completeness=source.map_completeness,
                    parent_map=source,
                    edit_metadata=edit_metadata,
                    mapping_metrics=description["mapping_metrics"],
                    active=False,
                )
                derived.pgm_file.save(f"{derived.id}_map.pgm", ContentFile(result["pgm"]), save=False)
                with source.yaml_file.open("rb") as yaml_stream:
                    derived.yaml_file.save(f"{derived.id}_map.yaml", ContentFile(yaml_stream.read()), save=False)
                if source.trajectory_file:
                    with source.trajectory_file.open("rb") as trace_stream:
                        derived.trajectory_file.save(f"{derived.id}_map.txt", ContentFile(trace_stream.read()), save=False)
                if source.mapping_trace:
                    with source.mapping_trace.open("rb") as trace_stream:
                        derived.mapping_trace.save(f"{derived.id}_mapping_trace.json", ContentFile(trace_stream.read()), save=False)
                derived.thumbnail.save(f"{derived.id}_preview.png", ContentFile(result["preview"]), save=False)
                derived.package_file.save(f"{derived.id}_map_package.zip", ContentFile(result["package"]), save=False)
                derived.save()
                _inherit_confidence_layer(source, derived)
        except Exception:
            if derived:
                for field in (
                    derived.pgm_file,
                    derived.yaml_file,
                    derived.thumbnail,
                    derived.trajectory_file,
                    derived.mapping_trace,
                    derived.package_file,
                ):
                    if field:
                        field.delete(save=False)
            raise

        data = MapDataSerializer(derived, context={"request": request}).data
        data["denoise"] = result["stats"]
        data["detail"] = "降噪版地图已生成，尚未激活；请核对回放与质量报告后手动切换。"
        return Response(data, status=status.HTTP_201_CREATED)


class MapDataPreviewView(APIView):
    """PGM地图预览视图 - 将PGM文件转换为可预览的PNG图像"""
    permission_classes = [permissions.AllowAny]

    def _png_response(self, content):
        response = HttpResponse(content, content_type='image/png')
        response["Cache-Control"] = "no-store, no-cache, must-revalidate"
        return response

    def get(self, request, pk):
        try:
            map_data = MapData.objects.get(pk=pk)
            width_param = request.query_params.get("w")
            if width_param and request.query_params.get("raw") not in {"1", "true"}:
                try:
                    width = max(64, min(int(width_param), 1200))
                except (TypeError, ValueError):
                    width = 320
                response = HttpResponse(self._cached_thumbnail(map_data, width), content_type="image/png")
                response["Cache-Control"] = "public, max-age=86400"
                return response

            
            if map_data.thumbnail and request.query_params.get("raw") not in {"1", "true"}:
                with open(map_data.thumbnail.path, 'rb') as f:
                    content = f.read()
                return self._png_response(content)
            
            if not map_data.pgm_file:
                return self._png_response(self._generate_placeholder_image())
            
            pgm_path = map_data.pgm_file.path
            raw_preview = request.query_params.get("raw") in {"1", "true"}
            png_data = self._pgm_to_png(pgm_path, max_size=None if raw_preview else 1200)
            
            return self._png_response(png_data)
            
        except MapData.DoesNotExist:
            return self._png_response(self._generate_placeholder_image())
        except Exception as e:
            print(f"Error generating preview: {e}")
            return self._png_response(self._generate_placeholder_image())

    def _cached_thumbnail(self, map_data, width):
        """Resize preview to `width` px and cache it on disk (media/maps/thumbnails)."""
        import os
        from io import BytesIO
        from PIL import Image

        src_path = map_data.thumbnail.path if map_data.thumbnail else None
        cache_dir = os.path.join(settings.MEDIA_ROOT, "maps", "thumbnails")
        os.makedirs(cache_dir, exist_ok=True)
        suffix = "crop" if width <= 400 else "full"
        cache_path = os.path.join(cache_dir, "%s_w%s_%s.png" % (map_data.id, width, suffix))

        if os.path.exists(cache_path) and (
            not src_path or os.path.getmtime(cache_path) >= os.path.getmtime(src_path)
        ):
            with open(cache_path, "rb") as fh:
                return fh.read()

        if src_path and os.path.exists(src_path):
            image = Image.open(src_path)
        elif map_data.pgm_file:
            image = Image.open(BytesIO(self._pgm_to_png(map_data.pgm_file.path, max_size=None)))
        else:
            return self._generate_placeholder_image()

        image = image.convert("RGB")
        if width <= 400:
            gray = image.convert("L")
            mask = gray.point(lambda value: 255 if value < 245 else 0)
            bbox = mask.getbbox()
            if bbox:
                pad = max(2, int(max(bbox[2] - bbox[0], bbox[3] - bbox[1]) * 0.03))
                image = image.crop((
                    max(0, bbox[0] - pad), max(0, bbox[1] - pad),
                    min(image.width, bbox[2] + pad), min(image.height, bbox[3] + pad),
                ))
        image.thumbnail((width, width), Image.Resampling.NEAREST)
        buffer = BytesIO()
        image.save(buffer, format="PNG", optimize=True)
        content = buffer.getvalue()
        try:
            with open(cache_path, "wb") as fh:
                fh.write(content)
        except OSError:
            pass
        return content

    def _pgm_to_png(self, pgm_path, max_size=1200):
        """将PGM文件转换为浏览器兼容的RGB PNG格式。"""
        from PIL import Image

        with open(pgm_path, 'rb') as f:
            header = f.readline().decode('ascii').strip()
            
            while True:
                line = f.readline().decode('ascii').strip()
                if not line.startswith('#'):
                    break
            
            dims = line.split()
            width, height = int(dims[0]), int(dims[1])
            
            max_val = int(f.readline().decode('ascii').strip())
            
            if header == 'P5':
                raw_data = f.read()
            elif header == 'P2':
                raw_data = bytearray()
                for line in f:
                    for val in line.decode('ascii').split():
                        raw_data.append(int(val))
            else:
                return self._generate_placeholder_image()

        expected_size = width * height
        if len(raw_data) < expected_size:
            return self._generate_placeholder_image()

        image = Image.frombytes("L", (width, height), bytes(raw_data[:expected_size]))
        if max_val != 255:
            image = image.point(lambda value: int((value / max_val) * 255))

        if max_size:
            image.thumbnail((max_size, max_size), Image.Resampling.NEAREST)
        image = image.convert("RGB")

        output = io.BytesIO()
        image.save(output, format="PNG", optimize=True)
        return output.getvalue()

    def _create_png(self, width, height, raw_data, original_width, max_val):
        """创建PNG图像"""
        import zlib
        
        signature = b'\x89PNG\r\n\x1a\n'
        
        ihdr_data = (
            width.to_bytes(4, 'big') +
            height.to_bytes(4, 'big') +
            b'\x08' +
            b'\x00' +
            b'\x00' +
            b'\x00' +
            b'\x00' +
            b'\x00'
        )
        ihdr = self._create_chunk(b'IHDR', ihdr_data)
        
        scale = width / original_width
        filtered_data = bytearray()
        
        for y in range(height):
            filtered_data.append(0)
            
            for x in range(width):
                orig_x = int(x / scale)
                orig_y = int(y / scale)
                orig_idx = orig_y * original_width + orig_x
                
                if orig_idx < len(raw_data):
                    gray = raw_data[orig_idx]
                    # 直接转换，不反转颜色
                    pixel = int((gray / max_val) * 255)
                else:
                    pixel = 255
                
                filtered_data.append(pixel)
        
        compressed = zlib.compress(filtered_data)
        idat = self._create_chunk(b'IDAT', compressed)
        
        iend = self._create_chunk(b'IEND', b'')
        
        return signature + ihdr + idat + iend

    def _create_chunk(self, type_bytes, data):
        """创建PNG chunk"""
        length = len(data).to_bytes(4, 'big')
        crc_data = type_bytes + data
        crc = self._crc32(crc_data).to_bytes(4, 'big')
        return length + type_bytes + data + crc

    def _crc32(self, data):
        """计算CRC32"""
        crc = 0xffffffff
        for byte in data:
            crc ^= byte
            for _ in range(8):
                crc = (crc >> 1) ^ (0xedb88320 if (crc & 1) else 0)
        return crc ^ 0xffffffff

    def _generate_placeholder_image(self):
        """生成浏览器兼容的占位符图像。"""
        from PIL import Image

        image = Image.new("RGB", (32, 32), (238, 242, 247))
        output = io.BytesIO()
        image.save(output, format="PNG")
        return output.getvalue()


class MapDataMappingTraceView(APIView):
    permission_classes = [permissions.AllowAny]

    def get(self, request, pk):
        map_data = get_object_or_404(MapData, pk=pk)
        if map_data.mapping_trace:
            try:
                with map_data.mapping_trace.open("rb") as stream:
                    return Response(json.loads(stream.read().decode("utf-8")))
            except (OSError, UnicodeDecodeError, json.JSONDecodeError):
                return Response({"detail": "建图轨迹文件损坏"}, status=status.HTTP_422_UNPROCESSABLE_ENTITY)
        if map_data.trajectory_file:
            samples = []
            try:
                with map_data.trajectory_file.open("rb") as stream:
                    lines = stream.read().decode("utf-8").splitlines()
                for index, line in enumerate(lines):
                    if not line.strip() or line.lstrip().startswith("#"):
                        continue
                    fields = line.split()
                    if len(fields) < 3:
                        continue
                    samples.append({
                        "index": index,
                        "stamp": None,
                        "slam": {"x": float(fields[0]), "y": float(fields[1]), "yaw": float(fields[2])},
                        "rtk": {"valid": False, "reason": "not_recorded"},
                    })
            except (OSError, UnicodeDecodeError, ValueError):
                return Response({"detail": "旧版建图轨迹文件损坏"}, status=status.HTTP_422_UNPROCESSABLE_ENTITY)
            return Response({"format": "roamerx.mapping-trace.legacy", "frame_id": "map", "alignment_locked": False, "samples": samples})
        return Response({"format": "roamerx.mapping-trace.empty", "frame_id": "map", "alignment_locked": False, "samples": []})


class MapDataSceneView(APIView):
    """Return the immutable rendering contract for the experimental scene viewer."""

    permission_classes = [permissions.IsAuthenticated]

    def get(self, request, pk):
        map_data = get_object_or_404(MapData, pk=pk)
        return Response(build_scene_manifest(map_data))


def _scene_input_payload(request, scene_input: MapSceneInput) -> dict:
    def file_url(kind, field):
        return request.build_absolute_uri(
            f"/api/maps/{scene_input.map_data_id}/scene-inputs/{scene_input.id}/files/{kind}/"
        ) if field else ""

    return {
        "id": str(scene_input.id),
        "map_id": scene_input.map_data_id,
        "point_cloud_url": file_url("point-cloud", scene_input.point_cloud),
        "calibration_url": file_url("calibration", scene_input.calibration),
        "trajectory_url": file_url("trajectory", scene_input.trajectory),
        "metadata": scene_input.metadata,
        "references": [
            {
                "id": str(item.id),
                "kind": item.kind,
                "name": item.original_name,
                "content_type": item.content_type,
                "size_bytes": item.size_bytes,
                "url": request.build_absolute_uri(
                    f"/api/maps/{scene_input.map_data_id}/scene-references/{item.id}/file/"
                ),
            }
            for item in scene_input.references.all()
        ],
        "created_at": scene_input.created_at.isoformat() if scene_input.created_at else "",
    }


def _scene_build_payload(request, build: MapSceneBuild) -> dict:
    config = build.config if isinstance(build.config, dict) else {}
    return {
        "id": str(build.id),
        "map_id": build.map_data_id,
        "scene_input_id": str(build.scene_input_id or ""),
        "robot_id": build.robot_id,
        "state": build.state,
        "stage": build.stage,
        "progress_percent": build.progress_percent,
        "command_id": str(build.command_id or ""),
        "config": config,
        "engine": str(config.get("engine") or "edge_ptv3"),
        "semantic_source": str(build.manifest.get("semantic_source") or "") if isinstance(build.manifest, dict) else "",
        "warnings": build.manifest.get("warnings", []) if isinstance(build.manifest, dict) else [],
        "metrics": build.metrics,
        "manifest": build.manifest,
        "error_message": build.error_message,
        "artifact_url": request.build_absolute_uri(
            f"/api/maps/{build.map_data_id}/scene-builds/{build.id}/artifact/"
        ) if build.artifact else "",
        "created_at": build.created_at,
        "updated_at": build.updated_at,
    }


class MapSceneInputView(APIView):
    permission_classes = [permissions.IsAuthenticated]

    def get(self, request, pk):
        map_data = get_object_or_404(MapData, pk=pk)
        rows = map_data.scene_inputs.prefetch_related("references")[:20]
        return Response([_scene_input_payload(request, item) for item in rows])

    def post(self, request, pk):
        map_data = get_object_or_404(MapData, pk=pk)
        point_cloud = request.FILES.get("point_cloud")
        calibration = request.FILES.get("calibration")
        trajectory = request.FILES.get("trajectory")
        references = request.FILES.getlist("references")
        if not point_cloud and not references and not calibration and not trajectory:
            return Response({"detail": "请至少上传一种场景输入"}, status=status.HTTP_400_BAD_REQUEST)
        if point_cloud and not point_cloud.name.lower().endswith(".pcd"):
            return Response({"detail": "点云仅支持 PCD"}, status=status.HTTP_400_BAD_REQUEST)
        try:
            metadata = json.loads(request.data.get("metadata") or "{}")
        except (TypeError, json.JSONDecodeError):
            return Response({"detail": "metadata 不是合法 JSON"}, status=status.HTTP_400_BAD_REQUEST)
        metadata = metadata if isinstance(metadata, dict) else {}
        if point_cloud:
            digest = hashlib.sha256()
            for chunk in point_cloud.chunks():
                digest.update(chunk)
            point_cloud.seek(0)
            metadata["point_cloud_sha256"] = digest.hexdigest()
        scene_input = MapSceneInput.objects.create(
            map_data=map_data,
            point_cloud=point_cloud,
            calibration=calibration,
            trajectory=trajectory,
            metadata=metadata,
            created_by=request.user,
        )
        for upload in references:
            content_type = str(upload.content_type or "")
            suffix = upload.name.lower()
            if content_type.startswith("image/") or suffix.endswith((".jpg", ".jpeg", ".png", ".webp")):
                kind = "image"
            elif content_type.startswith("video/") or suffix.endswith((".mp4", ".mov", ".mkv")):
                kind = "video"
            elif suffix.endswith((".mcap", ".bag", ".db", ".db3")):
                kind = "recording"
            else:
                continue
            MapSceneReference.objects.create(
                scene_input=scene_input,
                kind=kind,
                file=upload,
                original_name=upload.name[:256],
                content_type=content_type[:128],
                size_bytes=upload.size,
            )
        scene_input = MapSceneInput.objects.prefetch_related("references").get(pk=scene_input.pk)
        return Response(_scene_input_payload(request, scene_input), status=status.HTTP_201_CREATED)


class MapSceneInputFileView(APIView):
    permission_classes = [IsAuthenticatedOrDeviceCredential]

    def get(self, request, pk, input_id, kind):
        scene_input = get_object_or_404(MapSceneInput, pk=input_id, map_data_id=pk)
        field = {"point-cloud": scene_input.point_cloud, "calibration": scene_input.calibration, "trajectory": scene_input.trajectory}.get(kind)
        if not field:
            return Response({"detail": "文件不存在"}, status=status.HTTP_404_NOT_FOUND)
        return FileResponse(field.open("rb"), as_attachment=True, filename=field.name.rsplit("/", 1)[-1])


class MapSceneReferenceFileView(APIView):
    permission_classes = [IsAuthenticatedOrDeviceCredential]

    def get(self, request, pk, reference_id):
        item = get_object_or_404(MapSceneReference, pk=reference_id, scene_input__map_data_id=pk)
        return FileResponse(item.file.open("rb"), as_attachment=True, filename=item.original_name)


class MapSceneBuildView(APIView):
    permission_classes = [permissions.IsAuthenticated]

    def get(self, request, pk):
        map_data = get_object_or_404(MapData, pk=pk)
        build = map_data.scene_builds.first()
        if not build:
            return Response({"state": "unavailable", "progress_percent": 0})
        return Response(_scene_build_payload(request, build))

    def post(self, request, pk):
        map_data = get_object_or_404(MapData, pk=pk)
        scene_input = None
        if request.data.get("scene_input_id"):
            scene_input = get_object_or_404(MapSceneInput, pk=request.data["scene_input_id"], map_data=map_data)
        if scene_input is None and not map_data.package_file:
            return Response({"detail": "请上传 PCD，或选择包含点云的地图包"}, status=status.HTTP_400_BAD_REQUEST)
        use_ptv3 = bool(request.data.get("use_ptv3", False))
        build = MapSceneBuild.objects.create(
            map_data=map_data,
            scene_input=scene_input,
            robot=None,
            requested_by=request.user,
            state="queued",
            stage="queued",
            progress_percent=0,
            config={
                "engine": "server_code",
                "use_ptv3": use_ptv3,
                "grid_resolution_m": 0.35,
                "color_mode": "approximate_material",
            },
        )
        return Response(_scene_build_payload(request, build), status=status.HTTP_202_ACCEPTED)


class MapSceneBuildAnchorView(APIView):
    permission_classes = [permissions.IsAuthenticated]

    def post(self, request, pk, build_id):
        build = get_object_or_404(MapSceneBuild, pk=build_id, map_data_id=pk)
        anchors = request.data.get("anchors")
        if not isinstance(anchors, list) or len(anchors) < 3:
            return Response({"detail": "至少需要三个对应点"}, status=status.HTTP_400_BAD_REQUEST)
        build.anchors = anchors
        build.save(update_fields=["anchors", "updated_at"])
        return Response(_scene_build_payload(request, build))


class MapSceneBuildReviewView(APIView):
    permission_classes = [permissions.IsAuthenticated]

    def post(self, request, pk, build_id):
        build = get_object_or_404(MapSceneBuild, pk=build_id, map_data_id=pk)
        node_id = str(request.data.get("node_id") or "")
        action = str(request.data.get("action") or "")
        nodes = build.manifest.get("nodes") if isinstance(build.manifest.get("nodes"), list) else []
        eligible = [item for item in nodes if isinstance(item, dict) and not str(item.get("id") or "").startswith("road-link-")]
        if node_id not in {str(item.get("id") or "") for item in eligible}:
            return Response({"detail": "未找到可抽检的发布实例"}, status=status.HTTP_404_NOT_FOUND)
        if action not in {"correct", "incorrect"}:
            return Response({"detail": "action 必须是 correct 或 incorrect"}, status=status.HTTP_400_BAD_REQUEST)
        config = dict(build.config or {})
        labels = dict(config.get("validation_labels") or {})
        labels[node_id] = action == "correct"
        config["validation_labels"] = labels
        required = min(100, len(eligible))
        precision = sum(value is True for value in labels.values()) / max(1, len(labels))
        quality = dict(build.metrics or {})
        quality.update({
            "publish_precision_samples": len(labels),
            "publish_precision_required_samples": required,
            "publish_precision": precision,
            "publish_precision_verified": len(labels) >= required and precision > 0.90,
            "validation_labels": labels,
        })
        manifest = dict(build.manifest or {})
        manifest["quality"] = quality
        build.config = config
        build.metrics = quality
        build.manifest = manifest
        build.save(update_fields=["config", "metrics", "manifest", "updated_at"])
        return Response(_scene_build_payload(request, build))


class MapSceneBuildArtifactView(APIView):
    permission_classes = [IsAuthenticatedOrDeviceCredential]

    def get(self, request, pk, build_id):
        build = get_object_or_404(MapSceneBuild, pk=build_id, map_data_id=pk)
        if not build.artifact:
            return Response({"detail": "街区模型尚未生成"}, status=status.HTTP_404_NOT_FOUND)
        return FileResponse(build.artifact.open("rb"), content_type="model/gltf-binary")

    def post(self, request, pk, build_id):
        build = get_object_or_404(MapSceneBuild, pk=build_id, map_data_id=pk)
        if getattr(request, "device_robot", None) is not None and build.robot_id != request.device_robot.id:
            return Response({"detail": "设备凭证与构建任务不匹配"}, status=status.HTTP_403_FORBIDDEN)
        artifact = request.FILES.get("artifact")
        if not artifact:
            stage = str(request.data.get("stage") or "running")[:64]
            try:
                progress = max(build.progress_percent, min(99, int(request.data.get("progress_percent") or build.progress_percent)))
            except (TypeError, ValueError):
                progress = build.progress_percent
            build.state = "failed" if stage == "failed" else "running"
            build.stage = stage
            build.progress_percent = progress
            build.error_message = str(request.data.get("error_message") or "")
            build.finished_at = timezone.now() if build.state == "failed" else None
            build.save()
            return Response(_scene_build_payload(request, build))
        try:
            manifest = json.loads(request.data.get("manifest") or "{}")
        except json.JSONDecodeError:
            return Response({"detail": "manifest 不是合法 JSON"}, status=status.HTTP_400_BAD_REQUEST)
        build.artifact.save(f"street-block-{build.id}.glb", artifact, save=False)
        build.manifest = manifest if isinstance(manifest, dict) else {}
        build.metrics = build.manifest.get("quality") if isinstance(build.manifest.get("quality"), dict) else {}
        build.state = "review" if int(build.manifest.get("review_count") or 0) else "ready"
        build.stage = "review" if build.state == "review" else "completed"
        build.progress_percent = 100
        build.finished_at = timezone.now()
        build.error_message = ""
        build.save()

        description = _parse_map_description(build.map_data)
        scene = description.get("scene_manifest") if isinstance(description.get("scene_manifest"), dict) else {}
        scene["street_block"] = {
            **build.manifest,
            "available": True,
            "build_id": str(build.id),
            "url": f"/api/maps/{pk}/scene-builds/{build.id}/artifact/",
        }
        description["scene_manifest"] = scene
        build.map_data.description = json.dumps(description, ensure_ascii=False)
        build.map_data.save(update_fields=["description", "updated_at"])
        return Response(_scene_build_payload(request, build))


class MapDataSceneSemanticsView(APIView):
    """Receive a small, versioned static-scene result from the edge agent."""

    permission_classes = [IsAuthenticatedOrDeviceCredential]

    def post(self, request, pk):
        map_data = get_object_or_404(MapData, pk=pk)
        if getattr(request, "device_robot", None) is not None and map_data.robot_id != request.device_robot.id:
            return Response({"detail": "设备凭证与地图所属机器人不匹配"}, status=status.HTTP_403_FORBIDDEN)
        payload = request.data.get("scene_semantics", request.data)
        if not isinstance(payload, dict) or payload.get("schema") != "roamerx.scene-semantics.v1":
            return Response({"detail": "scene_semantics.schema 必须是 roamerx.scene-semantics.v1"}, status=status.HTTP_400_BAD_REQUEST)
        expected_checksum = _parse_map_description(map_data).get("package_sha256", "")
        received_checksum = str(payload.get("map_sha256") or "")
        if expected_checksum and received_checksum and expected_checksum != received_checksum:
            return Response({"detail": "语义结果与当前地图包校验和不匹配"}, status=status.HTTP_409_CONFLICT)
        instances = payload.get("instances")
        if not isinstance(instances, list) or len(instances) > 5000:
            return Response({"detail": "instances 必须是长度不超过 5000 的数组"}, status=status.HTTP_400_BAD_REQUEST)
        description = _parse_map_description(map_data)
        scene = description.get("scene_manifest") if isinstance(description.get("scene_manifest"), dict) else {}
        normalized = dict(payload)
        previous_semantics = scene.get("scene_semantics") if isinstance(scene.get("scene_semantics"), dict) else {}
        try:
            previous_revision = int(previous_semantics.get("revision") or 0)
        except (TypeError, ValueError):
            previous_revision = 0
        normalized["revision"] = str(previous_revision + 1)
        normalized["status"] = "review" if normalized.get("review_candidates") else "ready"
        scene["scene_semantics"] = normalized
        scene["static_assets"] = instances
        description["scene_manifest"] = scene
        map_data.description = json.dumps(description, ensure_ascii=False)
        map_data.save(update_fields=["description", "updated_at"])
        return Response(build_scene_manifest(map_data), status=status.HTTP_200_OK)


class MapDataSceneSemanticsStatusView(APIView):
    permission_classes = [permissions.IsAuthenticated]

    def get(self, request, pk):
        map_data = get_object_or_404(MapData, pk=pk)
        manifest = build_scene_manifest(map_data)
        return Response({"map_id": pk, "semantic_build": manifest["semantic_build"], "semantic_review": manifest["semantic_review"]})


class MapDataSceneSemanticsReviewView(APIView):
    permission_classes = [permissions.IsAuthenticated]

    def post(self, request, pk):
        map_data = get_object_or_404(MapData, pk=pk)
        description = _parse_map_description(map_data)
        scene = description.get("scene_manifest") if isinstance(description.get("scene_manifest"), dict) else {}
        semantics = scene.get("scene_semantics") if isinstance(scene.get("scene_semantics"), dict) else {}
        candidates = semantics.get("review_candidates") if isinstance(semantics.get("review_candidates"), list) else []
        candidate_id = str(request.data.get("candidate_id") or "").strip()
        action = str(request.data.get("action") or "").strip().lower()
        candidate = next((item for item in candidates if isinstance(item, dict) and str(item.get("id") or "") == candidate_id), None)
        if not candidate:
            return Response({"detail": "未找到待审核的候选目标"}, status=status.HTTP_404_NOT_FOUND)
        if action not in {"approve", "reject"}:
            return Response({"detail": "action 必须是 approve 或 reject"}, status=status.HTTP_400_BAD_REQUEST)
        remaining = [item for item in candidates if item is not candidate]
        instances = semantics.get("instances") if isinstance(semantics.get("instances"), list) else []
        if action == "approve":
            approved = dict(candidate)
            approved["review_state"] = "approved"
            if request.data.get("asset_id"):
                approved["asset_id"] = str(request.data["asset_id"])
            instances.append(approved)
        else:
            rejected = dict(candidate)
            rejected["review_state"] = "rejected"
            instances.append(rejected)
        semantics = dict(semantics)
        semantics["instances"] = instances
        semantics["review_candidates"] = remaining
        semantics["status"] = "review" if remaining else "ready"
        try:
            semantics["revision"] = str(int(semantics.get("revision") or 0) + 1)
        except (TypeError, ValueError):
            semantics["revision"] = "1"
        scene["scene_semantics"] = semantics
        scene["static_assets"] = instances
        description["scene_manifest"] = scene
        map_data.description = json.dumps(description, ensure_ascii=False)
        map_data.save(update_fields=["description", "updated_at"])
        return Response(build_scene_manifest(map_data), status=status.HTTP_200_OK)


class MapDataSceneCloudView(APIView):
    """Serve a bounded point-cloud preview with cache and byte-range support."""

    permission_classes = [permissions.IsAuthenticated]

    @staticmethod
    def _chunks(path, start, length, chunk_size=1024 * 1024):
        with path.open("rb") as stream:
            stream.seek(start)
            remaining = length
            while remaining > 0:
                chunk = stream.read(min(chunk_size, remaining))
                if not chunk:
                    return
                remaining -= len(chunk)
                yield chunk

    def get(self, request, pk):
        map_data = get_object_or_404(MapData, pk=pk)
        try:
            path, checksum, point_count = scene_cloud_path(map_data)
        except (OSError, zipfile.BadZipFile, SceneArtifactError, ValueError) as exc:
            return Response({"detail": str(exc)}, status=status.HTTP_422_UNPROCESSABLE_ENTITY)

        etag = f'"{checksum}-scene-{path.stat().st_size}"'
        if request.headers.get("If-None-Match") == etag:
            response = HttpResponse(status=304)
            response["ETag"] = etag
            return response

        file_size = path.stat().st_size
        start, end = 0, file_size - 1
        response_status = 200
        range_header = request.headers.get("Range", "")
        if range_header.startswith("bytes=") and "," not in range_header:
            left, separator, right = range_header[6:].partition("-")
            try:
                if not separator:
                    raise ValueError
                if left:
                    start = int(left)
                    end = int(right) if right else file_size - 1
                else:
                    suffix = int(right)
                    start = max(0, file_size - suffix)
                end = min(end, file_size - 1)
                if start < 0 or end < start or start >= file_size:
                    raise ValueError
                response_status = 206
            except ValueError:
                response = HttpResponse(status=416)
                response["Content-Range"] = f"bytes */{file_size}"
                return response

        length = end - start + 1
        response = StreamingHttpResponse(
            self._chunks(path, start, length),
            status=response_status,
            content_type="application/vnd.pointcloud",
        )
        response["Accept-Ranges"] = "bytes"
        response["Content-Length"] = str(length)
        response["ETag"] = etag
        response["Cache-Control"] = "private, max-age=86400"
        response["X-Point-Count"] = str(point_count)
        response["Content-Disposition"] = f'inline; filename="map-{map_data.pk}-scene.pcd"'
        if response_status == 206:
            response["Content-Range"] = f"bytes {start}-{end}/{file_size}"
        return response


class RobotMappingStatusView(APIView):
    """查询机器狗建图命令状态，包含连接状态和 edge_agent 真实建图状态机。"""
    permission_classes = [permissions.AllowAny]

    def get(self, request, robot_id):
        robot = get_object_or_404(Robot, pk=robot_id)
        command = (
            robot.remote_commands.filter(command_type__startswith="mapping.")
            .order_by("-issued_at")
            .first()
        )
        effective_connection_status = robot.effective_connection_status()
        latest_status = RobotStatusLatest.objects.filter(robot=robot).first()
        live_mapping = {}
        if latest_status and latest_status.raw_payload:
            live_mapping = latest_status.raw_payload.get("mapping") or {}
        live_progress = live_mapping.get("save_progress") or {}
        progress_is_current = not command
        if command and live_progress:
            try:
                progress_is_current = (
                    float(live_progress.get("updated_at_unix") or 0)
                    >= command.issued_at.timestamp() - 5
                )
            except (TypeError, ValueError):
                progress_is_current = False
        live_sample_is_current = bool(
            latest_status
            and (
                not command
                or progress_is_current
                or latest_status.sampled_at >= command.issued_at - timedelta(seconds=5)
            )
        )
        command_is_active = bool(
            command
            and command.status in {"created", "published", "accepted", "executing"}
        )
        # Edge Agent may publish its terminal mapping snapshot before the
        # command.result event reaches the cloud. Do not let the old command
        # status keep the indoor/outdoor controls locked in that brief (or
        # recovered) window.
        live_mapping_state = str(live_mapping.get("state") or "")
        live_mapping_terminal = bool(
            live_mapping
            and not live_mapping.get("process_alive")
            and live_mapping_state in {"exited", "completed", "failed", "cancelled"}
        )
        effective_command_status = command.status if command else "idle"
        if command_is_active and live_mapping_terminal:
            command_is_active = False
            effective_command_status = (
                "failed" if live_mapping_state == "failed"
                else "cancelled" if live_mapping_state == "cancelled"
                else "succeeded"
            )
        live_mapping_is_active = bool(
            live_mapping.get("process_alive")
            or live_mapping.get("state") not in {None, "idle"}
            or (live_progress and progress_is_current)
        )
        latest_map = MapData.objects.filter(robot=robot).order_by("-created_at").first()
        command_result = dict(command.result_payload or {}) if command else {}
        uploaded_map_id = str((command_result.get("upload_result") or {}).get("id") or "")
        successful_save_completed = bool(
            command
            and command.command_type == "mapping.save"
            and command.status == "succeeded"
            and uploaded_map_id
        )

        # 从 result_payload 提取 edge_agent 返回的真实 mapping state
        mapping_state = "idle"
        mapping_result = {}
        using_live_mapping = False
        if successful_save_completed:
            # A successful upload response is the authoritative completion
            # boundary.  Do not let a delayed telemetry sample (for example a
            # stale writing_pcd/65% file) reopen the finished save workflow.
            mapping_result = command_result
            mapping_result["state"] = "exited"
            completed_progress = dict(mapping_result.get("save_progress") or {})
            if completed_progress:
                completed_progress.update(
                    stage="completed",
                    progress_percent=100.0,
                    recoverable=False,
                    error_code="",
                    error="",
                )
                mapping_result["save_progress"] = completed_progress
            # The save command finishes as soon as the durable map package is
            # uploaded, while the motion-free localization check completes in a
            # background Edge thread. Merge only the live result for the same
            # saved map so the UI can leave "queued/running" without allowing
            # a later mapping run to overwrite this command's result.
            command_validation = mapping_result.get("post_save_validation") or {}
            live_validation = live_mapping.get("post_save_validation") or {}
            command_validation_map = str(
                command_validation.get("map_dir")
                or mapping_result.get("latest_session_dir")
                or mapping_result.get("active_map_dir")
                or ""
            )
            live_validation_map = str(live_validation.get("map_dir") or "")
            if (
                live_sample_is_current
                and command_validation_map
                and live_validation_map == command_validation_map
            ):
                mapping_result["post_save_validation"] = live_validation
            mapping_state = "exited"
        elif (
            live_mapping
            and live_sample_is_current
            and (not command_is_active or live_mapping_is_active)
        ):
            using_live_mapping = True
            mapping_result = live_mapping
            mapping_state = mapping_result.get("state", "idle")
        elif command and command.result_payload:
            mapping_result = command.result_payload
            mapping_state = mapping_result.get("state", "idle")
        elif command:
            status_map = {
                "created": "command_created",
                "published": "command_published",
                "accepted": "command_accepted",
                "rejected": "command_rejected",
                "timed_out": "command_timed_out",
                "succeeded": "idle",
                "failed": "command_failed",
            }
            mapping_state = status_map.get(command.status, command.status)

        if isinstance(live_mapping, dict) and isinstance(live_mapping.get("sensor_groups"), dict):
            mapping_result = dict(mapping_result or {})
            mapping_result["sensor_groups"] = live_mapping.get("sensor_groups")

        # Guard against Edge Agent returning stale live wall-clock duration
        # (now - started_at_unix) on stopped rosbag sessions (e.g. 2808 min).
        rb_cur = mapping_result.get("rosbag") if isinstance(mapping_result, dict) else None
        if isinstance(rb_cur, dict) and rb_cur.get("bag_dir") and not rb_cur.get("running"):
            cur_bag_dir = str(rb_cur.get("bag_dir") or "").strip()
            stop_cmd = (
                robot.remote_commands.filter(command_type="mapping.rosbag_stop", status="succeeded")
                .order_by("-issued_at")
                .first()
            )
            stop_rb = (stop_cmd.result_payload or {}).get("rosbag") if (stop_cmd and isinstance(stop_cmd.result_payload, dict)) else None
            if (
                isinstance(stop_rb, dict)
                and str(stop_rb.get("bag_dir") or "").strip() == cur_bag_dir
                and int(stop_rb.get("duration_seconds") or 0) > 0
            ):
                mapping_result = dict(mapping_result)
                rb_fixed = dict(rb_cur)
                rb_fixed["duration_seconds"] = int(stop_rb["duration_seconds"])
                mapping_result["rosbag"] = rb_fixed

        robot_current_map = {}
        if latest_status and latest_status.raw_payload:
            robot_current_map = latest_status.raw_payload.get("current_map") or {}
        if not robot_current_map:
            robot_current_map = {
                "map_id": robot.current_map_id,
                "map_version": robot.current_map_version,
            }
        live_error_message = str(live_progress.get("error") or "")
        current_error_code = (
            "MAPPING_SAVE_FAILED"
            if using_live_mapping and live_error_message
            else ("" if using_live_mapping else (command.error_code if command else ""))
        )
        current_error_message = (
            live_error_message
            if using_live_mapping
            else (command.error_message if command else "")
        )
        return Response(
            {
                "robot_id": robot.id,
                "robot_code": robot.code,
                "connection_status": effective_connection_status,
                "raw_connection_status": robot.connection_status,
                "robot_status": robot.status,
                "agent_version": robot.agent_version or "",
                "current_map": robot_current_map,
                "current_map_id": robot.current_map_id,
                "current_map_version": robot.current_map_version,
                "command_type": command.command_type if command else None,
                "mapping_state": mapping_state,
                "command_status": effective_command_status,
                "command_id": str(command.id) if command else None,
                "issued_at": command.issued_at if command else None,
                "acknowledged_at": command.acknowledged_at if command else None,
                "finished_at": command.finished_at if command else None,
                "error_code": current_error_code,
                "error_message": current_error_message,
                "last_command_error_code": command.error_code if command else "",
                "last_command_error_message": command.error_message if command else "",
                "result": mapping_result,
                "map_name": mapping_result.get("map_name", ""),
                "files": mapping_result.get("files", {}),
                "map_dir": mapping_result.get("map_dir", ""),
                "latest_map": MapDataSerializer(latest_map, context={"request": request}).data
                if latest_map
                else None,
                "last_seen_at": robot.last_seen_at,
                "updated_at": robot.updated_at,
            }
        )


class RobotMappingCommandView(APIView):
    permission_classes = [permissions.AllowAny]
    command_type = ""
    expiry_seconds = 120

    def build_payload(self, request, robot: Robot) -> dict:
        return {}

    def post(self, request, robot_id):
        robot = get_object_or_404(Robot, pk=robot_id)
        command = CommandService.create_robot_command(
            robot=robot,
            command_type=self.command_type,
            payload=self.build_payload(request, robot),
            operator=request.user if request.user.is_authenticated else None,
            expiry_seconds=self.expiry_seconds,
            trace_id=_request_trace_id(request),
        )
        return Response(
            {
                "command_id": str(command.id),
                "robot_id": robot.id,
                "robot_code": robot.code,
                "command_type": command.command_type,
                "status": command.status,
                "message": "建图命令已创建，等待 device worker 发布到 Edge Agent",
            },
            status=status.HTTP_202_ACCEPTED,
        )


class RobotMappingStartView(RobotMappingCommandView):
    command_type = "mapping.start"
    expiry_seconds = 120

    def build_payload(self, request, robot: Robot) -> dict:
        map_name = request.data.get("map_name") or f"{robot.name} 现场地图"
        mapping_type = request.data.get("mapping_type") or "indoor"
        scene_scope = request.data.get("scene_scope") or mapping_type
        if mapping_type not in {"indoor", "outdoor"}:
            raise ValidationError({"mapping_type": "必须是 indoor 或 outdoor"})
        if (mapping_type == "indoor") != (scene_scope == "indoor"):
            raise ValidationError({"scene_scope": "室内类型只能使用 indoor；室外类型只能使用 transition/outdoor"})
        return {
            "map_name": map_name,
            "route_hint": request.data.get("route_hint", ""),
            "operator_note": request.data.get("operator_note", ""),
            "record_rosbag": bool(request.data.get("record_rosbag", True)),
            "scene_scope": scene_scope,
            "mapping_type": mapping_type,
        }


class RobotMappingOriginStatusView(RobotMappingStatusView):
    """Origin status is part of the unified mapping snapshot; keep a focused REST alias."""


class RobotMappingSceneSemanticsView(RobotMappingCommandView):
    command_type = "mapping.scene_semantics"
    expiry_seconds = 1800

    def build_payload(self, request, robot: Robot) -> dict:
        map_id = request.data.get("map_id")
        if not str(map_id or "").isdigit():
            raise ValidationError({"map_id": "必须提供有效地图 ID"})
        map_data = get_object_or_404(MapData, pk=map_id, robot=robot)
        return {
            "map_id": str(map_data.id),
            "map_dir": request.data.get("map_dir", ""),
            "force": bool(request.data.get("force", False)),
        }


class RobotMappingOriginStartView(RobotMappingCommandView):
    command_type = "mapping.origin_start"
    expiry_seconds = 180

    def build_payload(self, request, robot: Robot) -> dict:
        scene_scope = request.data.get("scene_scope") or "outdoor"
        if scene_scope not in {"transition", "outdoor"}:
            raise ValidationError({"scene_scope": "锁定原点仅支持 transition 或 outdoor"})
        return {
            "map_name": request.data.get("map_name") or f"{robot.name} 室外地图",
            "route_hint": request.data.get("route_hint", ""),
            "mapping_type": "outdoor",
            "scene_scope": scene_scope,
            "mapping_session_id": request.data.get("mapping_session_id", ""),
            "record_rosbag": bool(request.data.get("record_rosbag", True)),
            "prepare_only": bool(request.data.get("prepare_only", False)),
        }


class RobotMappingOriginCancelView(RobotMappingCommandView):
    command_type = "mapping.origin_cancel"
    expiry_seconds = 60

    def build_payload(self, request, robot: Robot) -> dict:
        return {"mapping_session_id": request.data.get("mapping_session_id", "")}


class RobotMappingOriginExtractGlobalView(RobotMappingCommandView):
    command_type = "mapping.origin_extract_global"
    expiry_seconds = 120

    def build_payload(self, request, robot: Robot) -> dict:
        map_data = get_object_or_404(MapData, pk=request.data.get("map_id"), robot=robot)
        try:
            description = json.loads(map_data.description or "{}")
        except (TypeError, ValueError):
            description = {}
        origin_text = description.get("gnss_origin_yaml") or ""
        try:
            global_enu = yaml.safe_load(origin_text) if origin_text else {}
        except yaml.YAMLError as exc:
            raise ValidationError({"map_id": f"地图原点配置损坏: {exc}"}) from exc
        if not isinstance(global_enu, dict) or not global_enu.get("alignment_locked"):
            raise ValidationError({"map_id": "当前地图没有有效的锁定 ENU 原点"})
        return {
            "source_map_id": str(map_data.id),
            "source_map_name": map_data.name,
            "global_enu": global_enu,
        }


class RobotMappingSlamStartView(RobotMappingCommandView):
    command_type = "mapping.slam_start"
    expiry_seconds = 180

    def build_payload(self, request, robot: Robot) -> dict:
        mapping_type = request.data.get("mapping_type") or "indoor"
        if mapping_type not in {"indoor", "outdoor"}:
            raise ValidationError({"mapping_type": "必须是 indoor 或 outdoor"})
        scene_scope = request.data.get("scene_scope") or mapping_type
        if (mapping_type == "indoor") != (scene_scope == "indoor"):
            raise ValidationError({"scene_scope": "室内类型只能使用 indoor；室外类型只能使用 transition/outdoor"})
        return {
            "map_name": request.data.get("map_name") or f"{robot.name} 现场地图",
            "route_hint": request.data.get("route_hint", ""),
            "record_rosbag": bool(request.data.get("record_rosbag", True)),
            "mapping_type": mapping_type,
            "scene_scope": scene_scope,
            "mapping_session_id": request.data.get("mapping_session_id", ""),
        }


class RobotMappingBeginView(RobotMappingCommandView):
    command_type = "mapping.begin"
    expiry_seconds = 60

    def build_payload(self, request, robot: Robot) -> dict:
        return {
            "mapping_session_id": request.data.get("mapping_session_id", ""),
            "heading_check_confirmed": bool(request.data.get("heading_check_confirmed", False)),
        }


class RobotMappingSaveView(RobotMappingCommandView):
    command_type = "mapping.save"
    # Large outdoor map export includes keyframe filtering and submap building.
    expiry_seconds = 7200

    def build_payload(self, request, robot: Robot) -> dict:
        return {
            "map_name": request.data.get("map_name", ""),
            "mapping_session_id": request.data.get("mapping_session_id", ""),
        }


class RobotMappingCancelView(RobotMappingCommandView):
    command_type = "mapping.cancel"
    expiry_seconds = 60

    def build_payload(self, request, robot: Robot) -> dict:
        return {
            "reason": request.data.get("reason", "operator_cancel"),
            "mapping_session_id": request.data.get("mapping_session_id", ""),
        }


class RobotMappingRosbagStartView(RobotMappingCommandView):
    command_type = "mapping.rosbag_start"
    expiry_seconds = 60

    def build_payload(self, request, robot: Robot) -> dict:
        return {
            "map_name": request.data.get("map_name") or f"{robot.name} 纯录包",
            "label": request.data.get("label") or request.data.get("map_name") or "rosbag",
        }


class RobotMappingRosbagStopView(RobotMappingCommandView):
    command_type = "mapping.rosbag_stop"
    expiry_seconds = 60

    def build_payload(self, request, robot: Robot) -> dict:
        return {"reason": request.data.get("reason", "operator_stop")}


class RobotMappingSyncView(RobotMappingCommandView):
    """触发 Edge Agent 打包最近的地图文件并上传（不需要活跃建图会话）。"""
    command_type = "mapping.save"
    expiry_seconds = 1800

    def build_payload(self, request, robot: Robot) -> dict:
        # 不传 map_name，让 Edge Agent 使用 session 目录名（如 20260626_215355）
        return {}


class RobotNavigationStatusView(APIView):
    """查询机器狗导航栈状态和最近导航控制命令。"""
    permission_classes = [permissions.AllowAny]

    @staticmethod
    def _summary_status(latest):
        """Return only fields needed by readiness polling and guard duty.

        The full telemetry serializer includes diagnostics, sensor snapshots,
        power-service state, and other large JSON fields.  Loop transitions
        poll this endpoint repeatedly, so returning those fields (plus a large
        relocalization result) makes a simple readiness check fragile on weak
        links.
        """
        if latest is None:
            return None
        quality = latest.localization_quality or {}
        quality_keys = (
            "localization_fresh",
            "localization_sample_age_seconds",
            "localization_sampled_at",
            "sampled_at",
            "has_converged",
            "matching_error",
        )
        navigation = (latest.raw_payload or {}).get("navigation") or {}
        navigation_keys = (
            "requested_planar_speed_mps",
            "actual_planar_speed_mps",
            "requested_turn_speed_rps",
            "actual_turn_speed_rps",
            "requested_velocity_sample_age_seconds",
            "actual_velocity_sample_age_seconds",
            "localized_speed_mps",
        )
        return {
            "state_version": latest.state_version,
            "sampled_at": latest.sampled_at,
            "received_at": latest.received_at,
            "frame_id": latest.frame_id,
            "map_id": latest.map_id,
            "map_version": latest.map_version,
            "current_map": {
                "map_id": latest.map_id,
                "map_version": latest.map_version,
            },
            "x": latest.x,
            "y": latest.y,
            "z": latest.z,
            "yaw": latest.yaw,
            "speed_mps": latest.speed_mps,
            "localization_status": latest.localization_status,
            "localization_source_status": latest.localization_source_status,
            "localization_quality": {
                key: quality[key] for key in quality_keys if key in quality
            },
            "navigation": {
                key: navigation[key] for key in navigation_keys if key in navigation
            },
            "ros_ready": latest.ros_ready,
            "nav_ready": latest.nav_ready,
            "emergency_stop": latest.emergency_stop,
            "control_mode": latest.control_mode,
            "task_execution_id": (
                str(latest.task_execution_id) if latest.task_execution_id else None
            ),
        }

    def get(self, request, robot_id):
        robot = get_object_or_404(Robot, pk=robot_id)
        latest = RobotStatusLatest.objects.filter(robot=robot).first()
        summary = request.query_params.get("view") == "summary"
        command = robot.remote_commands.filter(
            command_type__in=[
                "nav.start", "nav.restart", "nav.recover", "nav.stop",
                "nav.initial_pose", "nav.relocalize",
            ]
        ).order_by("-issued_at").first()
        localization_command = None
        if not summary:
            localization_command = robot.remote_commands.filter(
                command_type__in=["nav.initial_pose", "nav.relocalize"]
            ).order_by("-issued_at").first()
        current_boundary = (
            MapNavigationBoundary.objects.filter(map_data_id=robot.current_map_id).first()
            if str(robot.current_map_id or "").isdigit()
            else None
        )

        def _command_payload(item, *, include_result=False):
            if not item:
                return None
            payload = {
                "id": str(item.id),
                "command_type": item.command_type,
                "status": item.status,
                "issued_at": item.issued_at,
                "published_at": item.published_at,
                "acknowledged_at": item.acknowledged_at,
                "finished_at": item.finished_at,
                "error_code": item.error_code,
                "error_message": item.error_message,
            }
            if include_result:
                payload["result_payload"] = item.result_payload or {}
                # The route planner restores a completed operator localization
                # attempt only when it can prove that the command belongs to
                # the selected map.  Do not expose the full command payload
                # in this lightweight status response; retain just the map
                # identity submitted by every nav.initial_pose/nav.relocalize
                # command (including Guard Duty initialization).
                command_payload = item.payload if isinstance(item.payload, dict) else {}
                route_snapshot = command_payload.get("route_snapshot")
                route_map = (
                    route_snapshot.get("map")
                    if isinstance(route_snapshot, dict)
                    and isinstance(route_snapshot.get("map"), dict)
                    else {}
                )
                map_payload = command_payload.get("map")
                map_payload = map_payload if isinstance(map_payload, dict) else {}
                map_id = (
                    command_payload.get("map_id")
                    or map_payload.get("map_id")
                    or route_map.get("map_id")
                )
                map_version = (
                    command_payload.get("map_version")
                    or map_payload.get("map_version")
                    or route_map.get("map_version")
                )
                payload["payload"] = {
                    "map_id": map_id,
                    "map_version": map_version,
                }
            return payload

        return Response(
            {
                "robot_id": robot.id,
                "robot_code": robot.code,
                "connection_status": robot.effective_connection_status(),
                "raw_connection_status": robot.connection_status,
                "current_map_id": robot.current_map_id,
                "current_map_version": robot.current_map_version,
                "localization_status": robot.localization_status,
                "ros_ready": robot.ros_ready,
                "nav_ready": robot.nav_ready,
                "status": (
                    self._summary_status(latest)
                    if summary
                    else (RobotStatusSerializer(latest).data if latest else None)
                ),
                "command": _command_payload(command),
                "localization_command": _command_payload(localization_command, include_result=True),
                "navigation_boundary": {
                    "revision": current_boundary.revision,
                    "active_revision": current_boundary.active_revision,
                    "apply_status": current_boundary.apply_status,
                    "apply_error": current_boundary.apply_error,
                } if current_boundary else None,
            }
        )


class RobotSystemLogListView(APIView):
    """Cursor-style structured logs for the route planner console."""

    permission_classes = [permissions.IsAuthenticated]

    def get(self, request, robot_id):
        robot = get_object_or_404(Robot, pk=robot_id)
        now = timezone.now()
        DebugLogSession.objects.filter(
            robot=robot,
            status__in=["starting", "active"],
            expires_at__lte=now,
        ).update(status="expired", stopped_at=now)
        queryset = SystemLog.objects.filter(robot=robot)
        levels = {item.upper() for item in request.query_params.get("levels", "").split(",") if item}
        modules = {item for item in request.query_params.get("modules", "").split(",") if item}
        if levels:
            queryset = queryset.filter(level__in=levels)
        if not request.user.is_staff:
            queryset = queryset.exclude(level="DEBUG")
        if modules:
            queryset = queryset.filter(module__in=modules)
        if request.query_params.get("route_id"):
            queryset = queryset.filter(route_id=request.query_params["route_id"])
        if request.query_params.get("waypoint_id"):
            queryset = queryset.filter(waypoint_id=request.query_params["waypoint_id"])
        if request.query_params.get("trace_id"):
            queryset = queryset.filter(trace_id=request.query_params["trace_id"])
        if request.query_params.get("task_execution_id"):
            queryset = queryset.filter(task_execution_id=request.query_params["task_execution_id"])
        if request.query_params.get("command_id"):
            queryset = queryset.filter(command_id=request.query_params["command_id"])
        if request.query_params.get("map_id"):
            queryset = queryset.filter(map_data_id=request.query_params["map_id"])
        query = str(request.query_params.get("q") or "").strip()
        if query:
            queryset = queryset.filter(
                Q(message__icontains=query) | Q(event_code__icontains=query) | Q(source__icontains=query)
            )
        after_cursor = _decode_log_cursor(request.query_params.get("after_cursor"))
        before_cursor = _decode_log_cursor(request.query_params.get("before_cursor"))
        after = parse_datetime(str(request.query_params.get("after") or "")) if not after_cursor else None
        before = parse_datetime(str(request.query_params.get("before") or "")) if not before_cursor else None
        if after_cursor:
            after_time, after_id = after_cursor
            queryset = queryset.filter(Q(occurred_at__gt=after_time) | Q(occurred_at=after_time, id__gt=after_id))
        elif after:
            queryset = queryset.filter(occurred_at__gt=after)
        if before_cursor:
            before_time, before_id = before_cursor
            queryset = queryset.filter(Q(occurred_at__lt=before_time) | Q(occurred_at=before_time, id__lt=before_id))
        elif before:
            queryset = queryset.filter(occurred_at__lt=before)
        try:
            limit = min(200, max(1, int(request.query_params.get("limit", 100))))
        except ValueError:
            return Response({"detail": "limit 参数无效"}, status=status.HTTP_400_BAD_REQUEST)
        rows = list(queryset.select_related("task_execution", "command", "map_data", "route")[:limit])
        active_debug = DebugLogSession.objects.filter(
            robot=robot,
            status__in=["starting", "active"],
            expires_at__gt=now,
        ).first()
        return Response({
            "results": SystemLogSerializer(rows, many=True).data,
            "cursor": _encode_log_cursor(rows[0]) if rows else request.query_params.get("after_cursor") or request.query_params.get("after"),
            "newest_cursor": _encode_log_cursor(rows[0]) if rows else None,
            "oldest_cursor": _encode_log_cursor(rows[-1]) if rows else None,
            "has_more": queryset.count() > len(rows),
            "debug_session": DebugLogSessionSerializer(active_debug).data if active_debug else None,
        })


class RobotSystemLogStreamView(APIView):
    """Database-backed SSE stream; works across Gunicorn workers."""

    permission_classes = [permissions.IsAuthenticated]

    def get(self, request, robot_id):
        robot = get_object_or_404(Robot, pk=robot_id)
        levels = {item.upper() for item in request.query_params.get("levels", "").split(",") if item}
        modules = {item for item in request.query_params.get("modules", "").split(",") if item}
        if not request.user.is_staff:
            levels.discard("DEBUG")
        if not levels:
            levels = {"INFO", "WARNING", "ERROR"} if not request.user.is_staff else set()
        trace_id = request.query_params.get("trace_id")
        if trace_id:
            try:
                trace_id = uuid.UUID(trace_id)
            except ValueError:
                raise ValidationError({"trace_id": "trace_id 必须是合法 UUID"})
        initial = request.query_params.get("after_cursor") or request.headers.get("Last-Event-ID")
        cursor = _decode_log_cursor(initial) if initial else None
        map_id = request.query_params.get("map_id")
        task_id = request.query_params.get("task_execution_id")
        command_id = request.query_params.get("command_id")
        route_id = request.query_params.get("route_id")
        waypoint_id = request.query_params.get("waypoint_id")
        query = str(request.query_params.get("q") or "").strip()

        def stream():
            nonlocal cursor
            last_keepalive = time.monotonic()
            try:
                yield "event: connected\ndata: {}\n\n"
                while True:
                    close_old_connections()
                    queryset = SystemLog.objects.filter(robot=robot)
                    if levels:
                        queryset = queryset.filter(level__in=levels)
                    if modules:
                        queryset = queryset.filter(module__in=modules)
                    if trace_id:
                        queryset = queryset.filter(trace_id=trace_id)
                    if map_id:
                        queryset = queryset.filter(map_data_id=map_id)
                    if task_id:
                        queryset = queryset.filter(task_execution_id=task_id)
                    if command_id:
                        queryset = queryset.filter(command_id=command_id)
                    if route_id:
                        queryset = queryset.filter(route_id=route_id)
                    if waypoint_id:
                        queryset = queryset.filter(waypoint_id=waypoint_id)
                    if query:
                        queryset = queryset.filter(
                            Q(message__icontains=query) | Q(event_code__icontains=query) | Q(source__icontains=query)
                        )
                    if cursor:
                        cursor_time, cursor_id = cursor
                        queryset = queryset.filter(
                            Q(occurred_at__gt=cursor_time) | Q(occurred_at=cursor_time, id__gt=cursor_id)
                        )
                    rows = list(queryset.select_related("task_execution", "command", "map_data", "route").order_by("occurred_at", "id")[:100])
                    for row in rows:
                        cursor = (row.occurred_at, row.id)
                        event_id = _encode_log_cursor(row)
                        payload = json.dumps(SystemLogSerializer(row).data, ensure_ascii=False, default=str)
                        yield f"id: {event_id}\nevent: system_log\ndata: {payload}\n\n"
                    now = time.monotonic()
                    if not rows and now - last_keepalive >= 15:
                        yield ": keepalive\n\n"
                        last_keepalive = now
                    time.sleep(1.0)
            finally:
                close_old_connections()

        response = StreamingHttpResponse(stream(), content_type="text/event-stream")
        response["Cache-Control"] = "no-cache"
        response["X-Accel-Buffering"] = "no"
        return response


class RobotSystemLogDiagnosticEventView(APIView):
    """Accept the small, explicit set of durable operator diagnostics."""

    permission_classes = [permissions.IsAuthenticated]
    ALLOWED_EVENTS = {"waypoint.edit_confirmed"}

    def post(self, request, robot_id):
        robot = get_object_or_404(Robot, pk=robot_id)
        event_code = str(request.data.get("event_code") or "")
        if event_code not in self.ALLOWED_EVENTS:
            return Response({"detail": "不允许记录该诊断事件"}, status=status.HTTP_400_BAD_REQUEST)
        route_id = request.data.get("route_id")
        route = get_object_or_404(PatrolRoute, pk=route_id, robot=robot)
        data = request.data.get("data") or {}
        if not isinstance(data, dict):
            return Response({"detail": "data 必须是对象"}, status=status.HTTP_400_BAD_REQUEST)
        log = emit_center_log(
            robot=robot,
            level="INFO",
            module="waypoint",
            event_code=event_code,
            message=str(request.data.get("message") or "航点编辑已确认"),
            data=data,
            route=route,
            map_data=route.map_data,
            trace_id=_request_trace_id(request),
            waypoint_id=request.data.get("waypoint_id") or "",
            waypoint_index=request.data.get("waypoint_index"),
        )
        return Response(SystemLogSerializer(log).data, status=status.HTTP_201_CREATED)


class RobotDebugLogSessionView(APIView):
    permission_classes = [permissions.IsAuthenticated]

    def post(self, request, robot_id):
        if not request.user.is_staff:
            return Response({"detail": "只有管理员可以开启 DEBUG 日志"}, status=status.HTTP_403_FORBIDDEN)
        robot = get_object_or_404(Robot, pk=robot_id)
        allowed_modules = {choice[0] for choice in SystemLog.MODULE_CHOICES}
        modules = request.data.get("modules") or sorted(allowed_modules)
        if not isinstance(modules, list) or not modules or any(module not in allowed_modules for module in modules):
            return Response({"detail": "DEBUG 模块无效"}, status=status.HTTP_400_BAD_REQUEST)
        try:
            duration_seconds = int(request.data.get("duration_seconds", 900))
            sample_hz = float(request.data.get("sample_hz", 1.0))
        except (TypeError, ValueError):
            return Response({"detail": "DEBUG 时长和采样率必须是数值"}, status=status.HTTP_400_BAD_REQUEST)
        if not 300 <= duration_seconds <= 1800:
            return Response({"detail": "DEBUG 时长必须在 5 到 30 分钟之间"}, status=status.HTTP_400_BAD_REQUEST)
        if not 0.1 <= sample_hz <= 5:
            return Response({"detail": "DEBUG 采样率必须在 0.1 到 5 Hz 之间"}, status=status.HTTP_400_BAD_REQUEST)
        now = timezone.now()
        DebugLogSession.objects.filter(
            robot=robot,
            status__in=["starting", "active"],
        ).update(status="stopped", stopped_at=now)
        session = DebugLogSession.objects.create(
            robot=robot,
            modules=modules,
            sample_hz=sample_hz,
            expires_at=now + timedelta(seconds=duration_seconds),
            created_by=request.user,
        )
        command = CommandService.create_robot_command(
            robot=robot,
            command_type="diagnostics.log_config",
            payload={
                "enabled": True,
                "session_id": str(session.id),
                "modules": modules,
                "sample_hz": sample_hz,
                "expires_at": session.expires_at.isoformat(),
            },
            operator=request.user,
            expiry_seconds=60,
            trace_id=_request_trace_id(request),
        )
        emit_center_log(
            robot=robot, level="INFO", module="system", event_code="debug.session_requested",
            message="已请求开启限时 DEBUG 日志", data={"modules": modules, "sample_hz": sample_hz, "duration_seconds": duration_seconds},
            command=command,
        )
        data = DebugLogSessionSerializer(session).data
        data["command_id"] = str(command.id)
        return Response(data, status=status.HTTP_201_CREATED)


class RobotDebugLogSessionDetailView(APIView):
    permission_classes = [permissions.IsAuthenticated]

    def delete(self, request, robot_id, session_id):
        if not request.user.is_staff:
            return Response({"detail": "只有管理员可以停止 DEBUG 日志"}, status=status.HTTP_403_FORBIDDEN)
        robot = get_object_or_404(Robot, pk=robot_id)
        session = get_object_or_404(DebugLogSession, pk=session_id, robot=robot)
        now = timezone.now()
        if session.status not in {"stopped", "expired"}:
            session.status = "stopped"
            session.stopped_at = now
            session.save(update_fields=["status", "stopped_at", "updated_at"])
        command = CommandService.create_robot_command(
            robot=robot,
            command_type="diagnostics.log_config",
            payload={"enabled": False, "session_id": str(session.id)},
            operator=request.user,
            expiry_seconds=60,
            trace_id=_request_trace_id(request),
        )
        emit_center_log(
            robot=robot, level="INFO", module="system", event_code="debug.session_stopped",
            message="已请求停止 DEBUG 日志", command=command,
        )
        return Response(status=status.HTTP_204_NO_CONTENT)


_ACTIVE_LOCALIZATION_COMMAND_STATES = {"created", "published", "accepted", "executing"}


def _active_localization_command(robot: Robot):
    return robot.remote_commands.filter(
        command_type__in=["nav.initial_pose", "nav.relocalize"],
        status__in=_ACTIVE_LOCALIZATION_COMMAND_STATES,
    ).order_by("-issued_at").first()


def _localization_command_busy_response(command: RemoteCommand):
    return Response(
        {
            "detail": "已有定位初始化正在执行，请等待当前操作完成。",
            "code": "LOCALIZATION_COMMAND_BUSY",
            "active_command": RemoteCommandSerializer(command).data,
        },
        status=status.HTTP_409_CONFLICT,
    )


class RobotNavigationCommandView(APIView):
    permission_classes = [permissions.AllowAny]
    command_type = ""
    expiry_seconds = 180

    def post(self, request, robot_id):
        robot = get_object_or_404(Robot, pk=robot_id)
        if self.command_type in {"nav.start", "nav.restart"} and robot.effective_connection_status() != "online":
            return Response(
                {"detail": "机器狗 Edge Agent 当前离线，无法启动导航栈。"},
                status=status.HTTP_409_CONFLICT,
            )
        if self.command_type == "nav.relocalize":
            active_command = _active_localization_command(robot)
            if active_command:
                return _localization_command_busy_response(active_command)
        command = CommandService.create_robot_command(
            robot=robot,
            command_type=self.command_type,
            payload={
                "reason": "route_planner_test",
                "map_id": str(request.data.get("map_id") or robot.current_map_id or ""),
                "map_version": request.data.get("map_version") or robot.current_map_version or "",
            },
            operator=request.user if request.user.is_authenticated else None,
            expiry_seconds=self.expiry_seconds,
            trace_id=_request_trace_id(request),
        )
        emit_center_log(
            robot=robot,
            level="INFO",
            module="relocalization" if self.command_type == "nav.relocalize" else "navigation",
            event_code=f"{self.command_type}.requested",
            message=f"已下发{command.get_command_type_display()}",
            data={"map_id": command.payload.get("map_id"), "map_version": command.payload.get("map_version")},
            command=command,
        )
        return Response(RemoteCommandSerializer(command).data, status=status.HTTP_202_ACCEPTED)


class RobotNavigationInitialPoseView(APIView):
    permission_classes = [permissions.AllowAny]

    def post(self, request, robot_id):
        robot = get_object_or_404(Robot, pk=robot_id)
        if robot.effective_connection_status() != "online":
            return Response(
                {"detail": "机器狗 Edge Agent 当前离线，无法设置初始定位。"},
                status=status.HTTP_409_CONFLICT,
            )
        active_command = _active_localization_command(robot)
        if active_command:
            return _localization_command_busy_response(active_command)
        seed_source = str(request.data.get("seed_source") or "").strip()
        supplied = [request.data.get(field) is not None for field in ("x", "y", "yaw")]
        if not any(supplied) and seed_source not in {"mapping_start", "last_trusted", "rtk"}:
            return Response({"detail": "初始定位需要 x、y、yaw 或建图起点。"}, status=status.HTTP_400_BAD_REQUEST)
        if any(supplied) and not all(supplied):
            return Response({"detail": "初始定位需要同时提供数值 x、y、yaw。"}, status=status.HTTP_400_BAD_REQUEST)
        try:
            coordinates = (
                {field: float(request.data[field]) for field in ("x", "y", "yaw")}
                if all(supplied)
                else {}
            )
            wait_seconds = float(request.data.get("wait_seconds") or 30.0)
        except (TypeError, ValueError, KeyError):
            return Response({"detail": "初始定位坐标和等待时间必须是数值。"}, status=status.HTTP_400_BAD_REQUEST)
        if not math.isfinite(wait_seconds) or wait_seconds <= 0:
            return Response({"detail": "初始定位等待时间必须是正数。"}, status=status.HTTP_400_BAD_REQUEST)
        start_navigation = request.data.get("start_navigation", False)
        if not isinstance(start_navigation, bool):
            return Response({"detail": "start_navigation 必须是布尔值。"}, status=status.HTTP_400_BAD_REQUEST)
        command = CommandService.create_robot_command(
            robot=robot,
            command_type="nav.initial_pose",
            payload={
                "reason": "outdoor_rtk_initialization" if seed_source == "rtk" else "manual_initial_pose",
                "frame_id": request.data.get("frame_id") or "map",
                "seed_source": seed_source,
                "wait_seconds": min(wait_seconds, 120.0),
                "start_navigation": start_navigation,
                **coordinates,
                "map_id": str(request.data.get("map_id") or robot.current_map_id or ""),
                "map_version": request.data.get("map_version") or robot.current_map_version or "",
            },
            operator=request.user if request.user.is_authenticated else None,
            expiry_seconds=60,
            trace_id=_request_trace_id(request),
        )
        emit_center_log(
            robot=robot, level="INFO", module="localization", event_code="localization.initial_pose_requested",
            message="已下发初始定位", data={"seed_source": seed_source, **coordinates}, command=command,
            pose=coordinates,
        )
        return Response(RemoteCommandSerializer(command).data, status=status.HTTP_202_ACCEPTED)


class RobotNavigationSingleGoalView(APIView):
    """通过 Nav2 直接执行一个地图坐标目标，不创建巡逻任务。"""
    permission_classes = [permissions.AllowAny]

    def post(self, request, robot_id):
        robot = get_object_or_404(Robot, pk=robot_id)
        if robot.effective_connection_status() != "online":
            return Response({"detail": "机器狗 Edge Agent 当前离线，无法执行单点导航。"}, status=status.HTTP_409_CONFLICT)
        try:
            coords = {field: float(request.data[field]) for field in ("x", "y", "yaw")}
        except (TypeError, ValueError, KeyError):
            return Response({"detail": "单点导航需要数值 x、y、yaw。"}, status=status.HTTP_400_BAD_REQUEST)
        global_controller = str(request.data.get("global_controller") or "theta_star").strip().lower()
        if global_controller not in {"theta_star", "navfn", "smac_hybrid"}:
            return Response(
                {"detail": "单点导航全局控制器只能是 Theta*、NavFn (A*) 或 Smac Hybrid A*。"},
                status=status.HTTP_400_BAD_REQUEST,
            )
        map_id = str(request.data.get("map_id") or robot.current_map_id or "")
        boundary = MapNavigationBoundary.objects.filter(map_data_id=map_id).first() if map_id.isdigit() else None
        boundary_revision = boundary.active_revision if boundary and boundary.active_revision > 0 else None
        if boundary_revision:
            active = boundary_payload(boundary, active=True)
            point = [coords["x"], coords["y"]]
            allowed, reason = point_allowed_by_boundary(point, active)
            if reason == "outside":
                return Response({"detail": "单点导航目标位于可行驶外边界之外"}, status=status.HTTP_400_BAD_REQUEST)
            if not allowed:
                return Response({"detail": "单点导航目标位于禁入区内"}, status=status.HTTP_400_BAD_REQUEST)
        command_payload = {
            "reason": "route_planner_single_goal",
            "frame_id": request.data.get("frame_id") or "map",
            "map_id": map_id,
            "map_version": request.data.get("map_version") or robot.current_map_version or "",
            "require_yaw": bool(request.data.get("require_yaw", True)),
            "global_controller": global_controller,
            **coords,
        }
        if boundary_revision:
            command_payload["boundary_revision"] = boundary_revision
        command = CommandService.create_robot_command(
            robot=robot, command_type="nav.single_goal",
            payload=command_payload,
            operator=request.user if request.user.is_authenticated else None,
            expiry_seconds=180,
            trace_id=_request_trace_id(request),
        )
        emit_center_log(
            robot=robot, level="INFO", module="planner", event_code="planner.single_goal_requested",
            message="已下发单点导航目标", data={**coords, "global_controller": global_controller}, command=command,
            pose=coords,
        )
        return Response(RemoteCommandSerializer(command).data, status=status.HTTP_202_ACCEPTED)


class RobotNavigationStartView(RobotNavigationCommandView):
    command_type = "nav.start"


class RobotNavigationRestartView(RobotNavigationCommandView):
    command_type = "nav.restart"


class RobotNavigationStopView(RobotNavigationCommandView):
    command_type = "nav.stop"
    expiry_seconds = 60


class RobotNavigationProbeView(RobotNavigationCommandView):
    command_type = "nav.status"
    expiry_seconds = 60


class RobotNavigationRecoverView(RobotNavigationCommandView):
    command_type = "nav.recover"
    expiry_seconds = 180


class RobotNavigationRelocalizeView(RobotNavigationCommandView):
    command_type = "nav.relocalize"
    expiry_seconds = 1200

    def build_payload(self, request, robot: Robot) -> dict:
        seed_source = str(request.data.get("seed_source") or "last_trusted").strip()
        if seed_source not in {
            "last_trusted", "mapping_start", "global", "progressive", "quick_then_global",
        }:
            raise ValueError("主动重定位方式必须是快速后全局、渐进初始化、可信位姿、建图起点或全局搜索")
        default_wait_seconds = 120.0 if seed_source in {"global", "quick_then_global"} else 180.0
        wait_seconds = float(request.data.get("wait_seconds") or default_wait_seconds)
        if not math.isfinite(wait_seconds) or wait_seconds <= 0:
            raise ValueError("主动重定位等待时间必须是正数")
        if seed_source == "progressive":
            wait_seconds = min(900.0, max(30.0, wait_seconds))
        payload = {
            "reason": "operator_active_relocalization",
            "seed_source": seed_source,
            "map_id": str(request.data.get("map_id") or robot.current_map_id or ""),
            "map_version": request.data.get("map_version") or robot.current_map_version or "",
            "wait_seconds": wait_seconds,
            "scene_scope": str(request.data.get("scene_scope") or "indoor").strip().lower(),
            "coordinate_mode": str(request.data.get("coordinate_mode") or "local_only").strip().lower(),
        }
        if seed_source == "progressive":
            raw_waypoints = request.data.get("waypoints") or []
            if not isinstance(raw_waypoints, list):
                raise ValueError("渐进初始化的航点必须是数组")
            if len(raw_waypoints) > 200:
                raise ValueError("渐进初始化最多支持 200 个路线航点")
            normalized_waypoints = []
            for index, waypoint in enumerate(raw_waypoints):
                if not isinstance(waypoint, dict):
                    raise ValueError(f"第 {index + 1} 个航点格式无效")
                try:
                    normalized_waypoints.append({
                        "x": float(waypoint["x"]),
                        "y": float(waypoint["y"]),
                        "yaw": float(waypoint.get("yaw") or 0.0),
                    })
                except (TypeError, ValueError, KeyError) as error:
                    raise ValueError(f"第 {index + 1} 个航点需要数值 x、y、yaw") from error
            payload["waypoints"] = normalized_waypoints
        supplied = [request.data.get(field) is not None for field in ("x", "y", "yaw")]
        if any(supplied):
            if not all(supplied):
                raise ValueError("主动重定位需要同时提供 x、y、yaw")
            payload.update({
                "x": float(request.data["x"]),
                "y": float(request.data["y"]),
                "yaw": float(request.data["yaw"]),
            })
        return payload

    def post(self, request, robot_id):
        robot = get_object_or_404(Robot, pk=robot_id)
        if robot.effective_connection_status() != "online":
            return Response({"detail": "机器狗 Edge Agent 当前离线。"}, status=status.HTTP_409_CONFLICT)
        try:
            payload = self.build_payload(request, robot)
        except (TypeError, ValueError) as error:
            return Response(
                {"detail": str(error) or "主动重定位的 x、y、yaw 必须同时为数值。"},
                status=status.HTTP_400_BAD_REQUEST,
            )
        command = CommandService.create_robot_command(
            robot=robot,
            command_type=self.command_type,
            payload=payload,
            operator=request.user if request.user.is_authenticated else None,
            expiry_seconds=self.expiry_seconds,
            trace_id=_request_trace_id(request),
        )
        return Response(RemoteCommandSerializer(command).data, status=status.HTTP_202_ACCEPTED)


class RobotSensorRestartView(APIView):
    permission_classes = [permissions.AllowAny]

    def post(self, request, robot_id):
        robot = get_object_or_404(Robot, pk=robot_id)
        if robot.effective_connection_status() != "online":
            return Response({"detail": "机器狗 Edge Agent 当前离线。"}, status=status.HTTP_409_CONFLICT)
        sensor = str(request.data.get("sensor") or "").strip().lower()
        if sensor not in {"lidar", "imu", "lidar_imu", "rtk"}:
            return Response({"detail": "仅支持重启雷达/IMU或 RTK。"}, status=status.HTTP_400_BAD_REQUEST)
        command = CommandService.create_robot_command(
            robot=robot,
            command_type="sensor.restart",
            payload={"sensor": sensor, "reason": "operator_sensor_recovery"},
            operator=request.user if request.user.is_authenticated else None,
            expiry_seconds=60,
        )
        return Response(RemoteCommandSerializer(command).data, status=status.HTTP_202_ACCEPTED)


class DeviceMapUploadView(APIView):
    """Edge Agent 上传现场建图结果。"""
    permission_classes = [permissions.AllowAny]

    def post(self, request):
        metadata_raw = request.data.get("metadata") or "{}"
        try:
            metadata = json.loads(metadata_raw) if isinstance(metadata_raw, str) else metadata_raw
        except json.JSONDecodeError:
            return Response({"detail": "metadata 不是合法 JSON"}, status=status.HTTP_400_BAD_REQUEST)

        robot_code = request.data.get("robot_code") or metadata.get("robot_code")
        robot = get_object_or_404(Robot, code=robot_code)
        map_name = request.data.get("map_name") or metadata.get("map_name") or f"{robot.name} 现场地图"
        package = request.FILES.get("map_package")
        if not package:
            return Response({"detail": "缺少 map_package 文件"}, status=status.HTTP_400_BAD_REQUEST)

        extracted: dict[str, bytes] = {}
        submap_files: dict[str, dict[str, bytes]] = {}
        map_set_manifest: dict = {}
        package_bytes = package.read()
        package_names: list[str] = []
        try:
            with zipfile.ZipFile(io.BytesIO(package_bytes)) as archive:
                package_names = archive.namelist()
                for name in archive.namelist():
                    if name in {"map.yaml", "map.pgm", "map_preview.png", "preview.png", "gnss_origin.yaml", "map.txt", "mapping_trace.json", "map_manifest.json", "scene_semantics.json", "trajectory_raw.csv", "trajectory_optimized.csv", "recording_manifest.yaml"}:
                        extracted[name] = archive.read(name)
                    elif name == "map_set/map_set_manifest.json":
                        map_set_manifest = json.loads(archive.read(name).decode("utf-8"))
                    elif name.startswith("map_set/"):
                        parts = name.split("/")
                        if len(parts) == 3 and parts[2] in {"map.yaml", "map.pgm", "map_preview.png", "submap.json"}:
                            submap_files.setdefault(parts[1], {})[parts[2]] = archive.read(name)
        except zipfile.BadZipFile:
            return Response({"detail": "map_package 不是合法 zip"}, status=status.HTTP_400_BAD_REQUEST)

        if "map.yaml" not in extracted or "map.pgm" not in extracted:
            return Response({"detail": "地图包必须包含 map.yaml 和 map.pgm"}, status=status.HTTP_400_BAD_REQUEST)

        yaml_metadata = _parse_simple_map_yaml(extracted["map.yaml"])
        width, height = _read_pgm_dimensions(extracted["map.pgm"])
        map_manifest = metadata.get("map_manifest") if isinstance(metadata.get("map_manifest"), dict) else {}
        if extracted.get("map_manifest.json"):
            try:
                parsed_manifest = json.loads(extracted["map_manifest.json"].decode("utf-8"))
                if isinstance(parsed_manifest, dict):
                    map_manifest = parsed_manifest
            except (UnicodeDecodeError, json.JSONDecodeError):
                pass
        scene_semantics = {}
        if extracted.get("scene_semantics.json"):
            try:
                candidate = json.loads(extracted["scene_semantics.json"].decode("utf-8"))
                if isinstance(candidate, dict) and candidate.get("schema") == "roamerx.scene-semantics.v1":
                    scene_semantics = candidate
            except (UnicodeDecodeError, json.JSONDecodeError):
                pass
        if map_manifest.get("completeness") == "complete" and "map.pcd" not in package_names:
            return Response(
                {"detail": "完整地图包必须包含 map.pcd，当前上传包无法用于三维 NDT 导航"},
                status=status.HTTP_400_BAD_REQUEST,
            )
        description = {
            "source": "edge_mapping",
            "map_version": metadata.get("map_version", ""),
            "mapping_session_id": metadata.get("mapping_session_id", ""),
            "source_map_dir": metadata.get("source_map_dir", ""),
            "dynamic_filter": metadata.get("dynamic_filter", {}),
            "slam_health": metadata.get("slam_health", {}),
            "rescue": metadata.get("rescue", {}),
            "route_hint": metadata.get("route_hint", ""),
            "files": metadata.get("files", []),
            "image": yaml_metadata.get("image", ""),
            "gnss_origin_yaml": extracted.get("gnss_origin.yaml", b"").decode("utf-8", errors="ignore")[:16384],
            "map_manifest": map_manifest,
            "scene_manifest": {"scene_semantics": scene_semantics} if scene_semantics else {},
            "coordinate_mode": map_manifest.get("coordinate_mode") or metadata.get("coordinate_mode", ""),
            "scene_scope": map_manifest.get("scene_scope") or metadata.get("scene_scope", ""),
            "localization_mode": map_manifest.get("localization_mode") or metadata.get("localization_mode", ""),
            "origin_status": map_manifest.get("origin_status") or metadata.get("origin_status", ""),
            "package_files": package_names,
            "package_sha256": hashlib.sha256(package_bytes).hexdigest(),
            "mapping_metrics": metadata.get("mapping_metrics", {}),
            "optimization": metadata.get("optimization", {}),
            "optimization_review": metadata.get("optimization_review", {}),
            "parent_map_id": metadata.get("parent_map_id", ""),
        }
        auto_activate = bool(metadata.get("auto_activate", False))
        with transaction.atomic():
            parent_map = None
            if str(metadata.get("parent_map_id") or "").isdigit():
                parent_map = MapData.objects.filter(
                    pk=int(metadata["parent_map_id"]), robot=robot
                ).first()
            map_data = MapData.objects.create(
                name=map_name,
                robot=robot,
                resolution=float(yaml_metadata.get("resolution") or metadata.get("resolution") or 0.05),
                width=width,
                height=height,
                origin=yaml_metadata.get("origin") or metadata.get("origin") or [],
                description=json.dumps(description, ensure_ascii=False),
                coordinate_mode=str(description.get("coordinate_mode") or ""),
                scene_scope=str(description.get("scene_scope") or ""),
                localization_mode=str(description.get("localization_mode") or ""),
                origin_status=str(description.get("origin_status") or ""),
                map_completeness=str(map_manifest.get("completeness") or ""),
                mapping_metrics=description.get("mapping_metrics") if isinstance(description.get("mapping_metrics"), dict) else {},
                parent_map=parent_map,
                edit_metadata={
                    "mode": "offline_loop_optimization",
                    "review": description.get("optimization_review") or {},
                } if parent_map else {},
            )
            map_data.yaml_file.save(f"{map_data.id}_map.yaml", ContentFile(extracted["map.yaml"]), save=False)
            if extracted.get("map.txt"):
                map_data.trajectory_file.save(f"{map_data.id}_map.txt", ContentFile(extracted["map.txt"]), save=False)
            if extracted.get("mapping_trace.json"):
                map_data.mapping_trace.save(f"{map_data.id}_mapping_trace.json", ContentFile(extracted["mapping_trace.json"]), save=False)
            map_data.pgm_file.save(f"{map_data.id}_map.pgm", ContentFile(extracted["map.pgm"]), save=False)
            preview = extracted.get("map_preview.png") or extracted.get("preview.png")
            if preview:
                map_data.thumbnail.save(f"{map_data.id}_preview.png", ContentFile(preview), save=False)
            map_data.package_file.save(f"{map_data.id}_map_package.zip", ContentFile(package_bytes), save=False)
            map_data.save()
            map_set = None
            if map_set_manifest and submap_files:
                map_set = MapSet.objects.create(
                    name=f"{map_name} 地图集",
                    robot=robot,
                    version=str(metadata.get("map_version") or ""),
                    manifest=map_set_manifest,
                )
                source_dir = str(metadata.get("source_map_dir") or "").rstrip("/")
                for sequence, submap in enumerate(map_set_manifest.get("submaps") or [], start=1):
                    submap_id = str(submap.get("submap_id") or "")
                    files = submap_files.get(submap_id) or {}
                    if not submap_id or "map.yaml" not in files or "map.pgm" not in files:
                        continue
                    submap_yaml = _parse_simple_map_yaml(files["map.yaml"])
                    submap_width, submap_height = _read_pgm_dimensions(files["map.pgm"])
                    local_submap_dir = f"{source_dir}/map_set/{submap_id}" if source_dir else ""
                    submap_description = {
                        "source": "edge_mapping_submap",
                        "map_set_id": map_set.id,
                        "submap_id": submap_id,
                        "source_map_dir": local_submap_dir,
                        "metadata": submap,
                    }
                    member_map = MapData.objects.create(
                        name=f"{map_name} / {submap_id}",
                        robot=robot,
                        resolution=float(submap_yaml.get("resolution") or 0.05),
                        width=submap_width,
                        height=submap_height,
                        origin=submap_yaml.get("origin") or [],
                        description=json.dumps(submap_description, ensure_ascii=False),
                    )
                    member_map.yaml_file.save(f"{member_map.id}_{submap_id}.yaml", ContentFile(files["map.yaml"]), save=False)
                    member_map.pgm_file.save(f"{member_map.id}_{submap_id}.pgm", ContentFile(files["map.pgm"]), save=False)
                    if files.get("map_preview.png"):
                        member_map.thumbnail.save(f"{member_map.id}_{submap_id}.png", ContentFile(files["map_preview.png"]), save=False)
                    member_map.save()
                    MapSetMember.objects.create(
                        map_set=map_set,
                        map_data=member_map,
                        sequence=sequence,
                        submap_id=submap_id,
                        metadata=submap,
                    )
            command = None
            if auto_activate:
                MapData.objects.filter(robot=robot, active=True).exclude(pk=map_data.pk).update(active=False)
                map_data.active = True
                map_data.save(update_fields=["active", "updated_at"])
                command = CommandService.create_robot_command(
                    robot=robot,
                    command_type="map.activate",
                    payload=_map_activation_payload(map_data, request),
                    operator=None,
                    expiry_seconds=120,
                )
        data = MapDataSerializer(map_data, context={"request": request}).data
        data["map_set"] = MapSetSerializer(map_set, context={"request": request}).data if map_set else None
        data["activation_command"] = RemoteCommandSerializer(command).data if command else None
        data["detail"] = (
            "地图已上传、设为活动地图，并已向机器狗下发地图切换命令。"
            if command
            else "地图已上传。"
        )
        return Response(data, status=status.HTTP_201_CREATED)


def _offline_description_dict(map_data) -> dict:
    if not map_data.description:
        return {}
    try:
        value = json.loads(map_data.description)
    except (TypeError, ValueError):
        return {}
    return value if isinstance(value, dict) else {}


def _write_offline_artifacts(map_data, payload_by_kind: dict, video_upload=None) -> list:
    """Write sidecar artifacts next to <id>_map.pgm (naming shared with map_sidecar)."""
    written = []
    if not map_data.pgm_file:
        return written
    try:
        pgm_path = Path(map_data.pgm_file.path)
    except (ValueError, NotImplementedError):
        return written
    stem = pgm_path.stem
    parent = pgm_path.parent
    parent.mkdir(parents=True, exist_ok=True)
    for kind, suffix in OFFLINE_ARTIFACT_SUFFIXES.items():
        content = payload_by_kind.get(kind)
        if content is None:
            continue
        (parent / f"{stem}{suffix}").write_bytes(content)
        written.append(kind)
    if video_upload is not None:
        ext = Path(str(getattr(video_upload, "name", "") or "")).suffix.lower()
        if ext not in OFFLINE_VIDEO_EXTS:
            ext = ".mp4"
        for other_ext in OFFLINE_VIDEO_EXTS:
            other = parent / f"{stem}_process{other_ext}"
            if other_ext != ext and other.exists():
                other.unlink()
        target = parent / f"{stem}_process{ext}"
        with open(target, "wb") as handle:
            for chunk in video_upload.chunks():
                handle.write(chunk)
        written.append("process_video")
    return written


def _build_offline_package(blobs: dict) -> bytes:
    buffer = io.BytesIO()
    with zipfile.ZipFile(buffer, "w", zipfile.ZIP_DEFLATED) as archive:
        mapping = (
            ("yaml", "map.yaml"),
            ("pgm", "map.pgm"),
            ("pcd", "map.pcd"),
            ("txt", "map.txt"),
            ("trace", "mapping_trace.json"),
            ("manifest", "map_manifest.json"),
            ("meta", "map_meta.json"),
            ("confidence", "confidence.pgm"),
            ("semantic_layers", "semantic_layers.json"),
            ("semantic_png", "semantic_classes.png"),
            ("report", "report.json"),
            ("scene_semantics", "scene_semantics.json"),
            ("image", "map_preview.png"),
        )
        for kind, name in mapping:
            content = blobs.get(kind)
            if content is not None:
                archive.writestr(name, content)
    return buffer.getvalue()


class MapOfflineUploadView(APIView):
    """离线建图成果上传：地图栅格/点云 + 质量评估(map_meta.json)/置信度/语义分层/过程视频等。"""
    permission_classes = [permissions.AllowAny]

    def post(self, request):
        buckets = _collect_offline_uploads(request)
        robot_code = str(request.data.get("robot_code") or "").strip()
        robot = Robot.objects.filter(code=robot_code).first() if robot_code else None
        if robot is None:
            return Response(
                {"detail": "请提供有效的 robot_code（例如 ZSL-1A-07）"},
                status=status.HTTP_400_BAD_REQUEST,
            )
        yaml_upload = _first_offline_upload(buckets, "yaml")
        pgm_upload = _first_offline_upload(buckets, "pgm", "raw_pgm")
        if yaml_upload is None or pgm_upload is None:
            return Response({"detail": "离线地图上传至少需要 map.yaml 与 map.pgm"}, status=status.HTTP_400_BAD_REQUEST)
        blobs: dict = {}
        for kind, items in buckets.items():
            if kind in {"yaml", "process_video", "other", "json"} or not items:
                continue
            blobs[kind] = _read_upload_bytes(items[0])
        yaml_bytes = _read_upload_bytes(yaml_upload)
        pgm_bytes = _read_upload_bytes(pgm_upload)
        blobs["yaml"] = yaml_bytes
        blobs["pgm"] = pgm_bytes
        yaml_metadata = _parse_simple_map_yaml(yaml_bytes)
        width, height = _read_pgm_dimensions(pgm_bytes)
        if width <= 0 or height <= 0:
            return Response({"detail": "map.pgm 不是合法的 P2/P5 PGM 文件"}, status=status.HTTP_400_BAD_REQUEST)

        manifest = {}
        if blobs.get("manifest"):
            try:
                parsed = json.loads(blobs["manifest"].decode("utf-8", errors="ignore"))
                manifest = parsed if isinstance(parsed, dict) else {}
            except (ValueError, UnicodeDecodeError):
                manifest = {}
        meta = {}
        if blobs.get("meta"):
            try:
                parsed = json.loads(blobs["meta"].decode("utf-8", errors="ignore"))
                meta = parsed if isinstance(parsed, dict) else {}
            except (ValueError, UnicodeDecodeError):
                meta = {}
        scene_semantics = {}
        if blobs.get("scene_semantics"):
            try:
                candidate = json.loads(blobs["scene_semantics"].decode("utf-8", errors="ignore"))
                if isinstance(candidate, dict) and candidate.get("schema") == "roamerx.scene-semantics.v1":
                    scene_semantics = candidate
            except (ValueError, UnicodeDecodeError):
                scene_semantics = {}
        metadata = request.data.get("metadata")
        if isinstance(metadata, str) and metadata.strip():
            try:
                metadata = json.loads(metadata)
            except json.JSONDecodeError:
                metadata = {}
        if not isinstance(metadata, dict):
            metadata = {}
        map_name = str(
            request.data.get("map_name") or metadata.get("map_name") or yaml_metadata.get("name") or f"{robot.name} 离线地图"
        ).strip()[:128]
        activate_raw = request.data.get("activate", metadata.get("activate", False))
        activate = activate_raw if isinstance(activate_raw, bool) else str(activate_raw).strip().lower() in {"1", "true", "yes", "on"}
        parent_map = None
        parent_id = metadata.get("parent_map_id") or request.data.get("parent_map_id")
        if str(parent_id or "").isdigit():
            parent_map = MapData.objects.filter(pk=int(parent_id), robot=robot).first()

        description = {
            "source": "offline_upload",
            "map_version": str(metadata.get("map_version") or manifest.get("version") or meta.get("version") or ""),
            "files": sorted(name for items in buckets.values() for name in [getattr(item, "name", "") for item in items] if name),
            "image": yaml_metadata.get("image", ""),
            "map_manifest": manifest,
            "scene_manifest": {"scene_semantics": scene_semantics} if scene_semantics else {},
            "coordinate_mode": str(manifest.get("coordinate_mode") or metadata.get("coordinate_mode") or meta.get("coordinate_mode") or ""),
            "scene_scope": str(manifest.get("scene_scope") or metadata.get("scene_scope") or meta.get("scene_scope") or ""),
            "localization_mode": str(manifest.get("localization_mode") or metadata.get("localization_mode") or meta.get("localization_mode") or ""),
            "origin_status": str(manifest.get("origin_status") or metadata.get("origin_status") or meta.get("origin_status") or ""),
            "mapping_metrics": manifest.get("mapping_metrics") if isinstance(manifest.get("mapping_metrics"), dict) else (metadata.get("mapping_metrics") or {}),
            "offline_artifacts": [],
        }
        with transaction.atomic():
            map_data = MapData.objects.create(
                name=map_name,
                robot=robot,
                resolution=float(yaml_metadata.get("resolution") or metadata.get("resolution") or 0.05),
                width=width,
                height=height,
                origin=yaml_metadata.get("origin") or [],
                description=json.dumps(description, ensure_ascii=False),
                coordinate_mode=description["coordinate_mode"][:32],
                scene_scope=description["scene_scope"][:32],
                localization_mode=description["localization_mode"][:32],
                origin_status=description["origin_status"][:32],
                map_completeness=str(manifest.get("completeness") or "")[:32],
                mapping_metrics=description["mapping_metrics"] if isinstance(description["mapping_metrics"], dict) else {},
                parent_map=parent_map,
            )
            map_data.yaml_file.save(f"{map_data.id}_map.yaml", ContentFile(yaml_bytes), save=False)
            map_data.pgm_file.save(f"{map_data.id}_map.pgm", ContentFile(pgm_bytes), save=False)
            if blobs.get("txt"):
                map_data.trajectory_file.save(f"{map_data.id}_map.txt", ContentFile(blobs["txt"]), save=False)
            if blobs.get("trace"):
                map_data.mapping_trace.save(f"{map_data.id}_mapping_trace.json", ContentFile(blobs["trace"]), save=False)
            if blobs.get("image"):
                thumb_upload = _first_offline_upload(buckets, "image")
                suffix = ".jpg" if str(getattr(thumb_upload, "name", "") or "").lower().endswith((".jpg", ".jpeg")) else ".png"
                map_data.thumbnail.save(f"{map_data.id}_preview{suffix}", ContentFile(blobs["image"]), save=False)
            package_bytes = _build_offline_package(blobs)
            map_data.package_file.save(f"{map_data.id}_map_package.zip", ContentFile(package_bytes), save=False)
            map_data.save()
            written = _write_offline_artifacts(
                map_data, blobs, video_upload=_first_offline_upload(buckets, "process_video")
            )
            description["offline_artifacts"] = sorted(set(written))
            map_data.description = json.dumps(description, ensure_ascii=False)
            map_data.save(update_fields=["description", "updated_at"])
            command = None
            if activate:
                MapData.objects.filter(robot=robot, active=True).exclude(pk=map_data.pk).update(active=False)
                map_data.active = True
                map_data.save(update_fields=["active", "updated_at"])
                command = CommandService.create_robot_command(
                    robot=robot,
                    command_type="map.activate",
                    payload=_map_activation_payload(map_data, request),
                    operator=request.user if request.user.is_authenticated else None,
                    expiry_seconds=120,
                    trace_id=_request_trace_id(request),
                )
        data = MapDataSerializer(map_data, context={"request": request}).data
        data["activation_command"] = RemoteCommandSerializer(command).data if command else None
        data["detail"] = "离线地图已上传" + ("，并已设为活动地图。" if activate else "。")
        return Response(data, status=status.HTTP_201_CREATED)


class MapOfflineArtifactsView(APIView):
    """为已有地图更新离线成果 sidecar（质量评估/置信度/语义分层/证据报告/过程视频/轨迹）。"""
    permission_classes = [permissions.AllowAny]

    def get(self, request, pk):
        map_data = get_object_or_404(MapData, pk=pk)
        return Response(MapDataSerializer(map_data, context={"request": request}).data)

    def post(self, request, pk):
        map_data = get_object_or_404(MapData, pk=pk)
        buckets = _collect_offline_uploads(request)
        sidecar_kinds = {"meta", "confidence", "semantic_layers", "semantic_png", "report", "trace", "txt"}
        if not any(buckets.get(kind) for kind in sidecar_kinds | {"process_video"}):
            return Response(
                {"detail": "没有识别到可更新的离线成果文件（map_meta.json / confidence.pgm / semantic_layers.json / topdown_classes.png / report.json / 过程 mp4 / mapping_trace.json 等）"},
                status=status.HTTP_400_BAD_REQUEST,
            )
        blobs = {}
        for kind in ("meta", "confidence", "semantic_layers", "semantic_png", "report", "trace", "txt"):
            upload = _first_offline_upload(buckets, kind)
            if upload is not None:
                blobs[kind] = _read_upload_bytes(upload)
        video = _first_offline_upload(buckets, "process_video")
        if blobs.get("trace"):
            map_data.mapping_trace.save(f"{map_data.id}_mapping_trace.json", ContentFile(blobs["trace"]), save=False)
        if blobs.get("txt") and map_data.trajectory_file is None:
            map_data.trajectory_file.save(f"{map_data.id}_map.txt", ContentFile(blobs["txt"]), save=False)
        written = _write_offline_artifacts(map_data, blobs, video_upload=video)
        description = _offline_description_dict(map_data)
        description.setdefault("source", "offline_upload")
        description["offline_artifacts"] = sorted(set(list(description.get("offline_artifacts") or []) + written))
        map_data.description = json.dumps(description, ensure_ascii=False)
        map_data.save()
        return Response(MapDataSerializer(map_data, context={"request": request}).data)


class PatrolRouteListView(APIView):
    """巡逻路线列表视图"""
    permission_classes = [permissions.AllowAny]

    def get(self, request):
        summary = request.query_params.get("view") == "summary"
        routes = PatrolRoute.objects.select_related("robot", "map_data", "map_set").all()
        if summary:
            routes = routes.prefetch_related(
                Prefetch(
                    "executions",
                    queryset=TaskExecution.objects.order_by("-created_at")[:1],
                    to_attr="recent_executions",
                )
            )
        serializer_class = PatrolRouteSummarySerializer if summary else PatrolRouteSerializer
        serializer = serializer_class(routes, many=True)
        return Response(serializer.data)

    def post(self, request):
        serializer = PatrolRouteSerializer(data=request.data)
        serializer.is_valid(raise_exception=True)
        try:
            route = serializer.save()
        except IntegrityError:
            return Response(
                {"code": "ROUTE_NAME_EXISTS", "detail": "路线名称已存在，请修改名称后再新建"},
                status=status.HTTP_409_CONFLICT,
            )
        emit_center_log(
            robot=route.robot, level="INFO", module="waypoint", event_code="route.created",
            message=f"路线“{route.name}”已创建",
            data={"route_id": route.id, "waypoint_count": len(route.waypoints or []), "global_controller": route.global_controller},
            map_data=route.map_data, route=route, trace_id=_request_trace_id(request),
        )
        return Response(serializer.data, status=status.HTTP_201_CREATED)


class PatrolRouteDetailView(APIView):
    """巡逻路线详情视图"""
    permission_classes = [permissions.AllowAny]

    def get(self, request, pk):
        try:
            route = PatrolRoute.objects.get(pk=pk)
            serializer = PatrolRouteSerializer(route)
            return Response(serializer.data)
        except PatrolRoute.DoesNotExist:
            return Response({"detail": "路线不存在"}, status=status.HTTP_404_NOT_FOUND)

    def put(self, request, pk):
        try:
            route = PatrolRoute.objects.get(pk=pk)
            before = list(route.waypoints or [])
            serializer = PatrolRouteSerializer(route, data=request.data, partial=True)
            serializer.is_valid(raise_exception=True)
            try:
                route = serializer.save()
            except IntegrityError:
                return Response(
                    {"code": "ROUTE_NAME_EXISTS", "detail": "路线名称已存在，请修改名称后再新建"},
                    status=status.HTTP_409_CONFLICT,
                )
            emit_center_log(
                robot=route.robot, level="INFO", module="waypoint", event_code="route.waypoints_updated",
                message=f"路线“{route.name}”航点配置已更新",
                data={
                    "route_id": route.id,
                    "before_count": len(before),
                    "after_count": len(route.waypoints or []),
                    "before": before,
                    "after": route.waypoints or [],
                },
                map_data=route.map_data, route=route, trace_id=_request_trace_id(request),
            )
            return Response(serializer.data)
        except PatrolRoute.DoesNotExist:
            return Response({"detail": "路线不存在"}, status=status.HTTP_404_NOT_FOUND)

    def delete(self, request, pk):
        try:
            route = PatrolRoute.objects.get(pk=pk)
            route.delete()
            return Response(status=status.HTTP_204_NO_CONTENT)
        except PatrolRoute.DoesNotExist:
            return Response({"detail": "路线不存在"}, status=status.HTTP_404_NOT_FOUND)
        except ProtectedError:
            return Response(
                {"detail": "该路线已被巡检任务、巡检计划或执行记录引用，请先解绑后再删除。"},
                status=status.HTTP_409_CONFLICT,
            )


def validate_task_execution_readiness(task: PatrolTask) -> Response | None:
    CommandService.ensure_task_start_allowed(task.robot)
    if not task.enabled:
        return Response({"detail": "TASK_DISABLED"}, status=status.HTTP_409_CONFLICT)
    if task.route is None:
        return Response({"detail": "TASK_ROUTE_MISSING"}, status=status.HTTP_409_CONFLICT)
    if task.robot.effective_connection_status() != "online":
        return Response(
            {"detail": "机器狗 Edge Agent 当前离线，无法立即执行巡检任务。请先启动 Edge Agent 并确认设备在线。"},
            status=status.HTTP_409_CONFLICT,
        )
    if task.robot.localization_status != "normal" or not task.robot.nav_ready:
        return Response(
            {"detail": "机器狗定位或导航栈未就绪，请先在路径规划页面启动导航栈，并等待定位状态变为 normal、Nav2 ready 后再执行。"},
            status=status.HTTP_409_CONFLICT,
        )
    return None


def parse_loop_execution_context(data) -> tuple[bool, uuid.UUID | None, int]:
    loop_execution = data.get("loop_execution", False)
    if not isinstance(loop_execution, bool):
        raise ValueError("loop_execution 必须是布尔值")
    if not loop_execution:
        return False, None, 1
    raw_session_id = data.get("loop_session_id")
    try:
        loop_session_id = uuid.UUID(str(raw_session_id)) if raw_session_id else uuid.uuid4()
    except (TypeError, ValueError, AttributeError) as exc:
        raise ValueError("loop_session_id 必须是 UUID") from exc
    try:
        round_number = int(data.get("round_number", 1))
    except (TypeError, ValueError) as exc:
        raise ValueError("round_number 必须是正整数") from exc
    if round_number < 1:
        raise ValueError("round_number 必须是正整数")
    return True, loop_session_id, round_number


def _existing_loop_execution(loop_session_id, round_number):
    return TaskExecutionService.find_loop_execution(loop_session_id, round_number)


def _create_and_dispatch_execution(
    task,
    operator,
    *,
    loop_session_id,
    round_number,
    command_options,
    trace_id=None,
    execution_source="task_center",
):
    """Create one task.start command, replaying the same loop round safely.

    SQLite can surface a transient writer lock when task telemetry and a new
    round arrive together. Retry only that specific error; all other database
    failures remain visible.
    """
    for attempt in range(2):
        existing = _existing_loop_execution(loop_session_id, round_number)
        if existing is not None:
            return existing, False
        try:
            with transaction.atomic():
                execution = TaskExecutionService.create_execution(
                    task,
                    operator,
                    loop_session_id=loop_session_id,
                    round_number=round_number,
                    execution_source=execution_source,
                )
                CommandService.create(
                    execution,
                    "task.start",
                    operator,
                    command_options=command_options,
                    trace_id=trace_id,
                )
            return execution, True
        except (IntegrityError, TaskStateError):
            existing = _existing_loop_execution(loop_session_id, round_number)
            if existing is not None:
                return existing, False
            raise
        except OperationalError as exc:
            if "database is locked" not in str(exc).lower() or attempt >= 1:
                raise
            close_old_connections()
            time.sleep(0.15)
    raise RuntimeError("unreachable task dispatch retry state")


def _task_execution_response(execution, created):
    response = Response(
        TaskExecutionSerializer(execution).data,
        status=status.HTTP_201_CREATED if created else status.HTTP_200_OK,
    )
    if not created:
        response["X-Idempotent-Replay"] = "true"
    return response


class PatrolRouteExecuteView(APIView):
    """直接执行一条已保存路线。"""
    permission_classes = [permissions.AllowAny]

    def post(self, request, pk):
        record_rosbag = request.data.get("record_rosbag")
        if record_rosbag is not None and not isinstance(record_rosbag, bool):
            return Response({"detail": "record_rosbag 必须是布尔值"}, status=status.HTTP_400_BAD_REQUEST)
        try:
            loop_execution, loop_session_id, round_number = parse_loop_execution_context(request.data)
            loop_total = int(request.data.get("loop_total", 1) or 1)
            if not 1 <= loop_total <= 100:
                raise ValueError("loop_total 必须在 1 到 100 之间")
        except ValueError as exc:
            return Response({"detail": str(exc)}, status=status.HTTP_400_BAD_REQUEST)
        route = get_object_or_404(
            PatrolRoute.objects.select_related("robot", "map_data"),
            pk=pk,
        )
        if record_rosbag is None:
            record_rosbag = bool(route.record_rosbag)
        existing = _existing_loop_execution(loop_session_id, round_number)
        if existing is not None:
            return _task_execution_response(existing, False)
        CommandService.ensure_task_start_allowed(route.robot)
        now = timezone.now()
        task_name = f"路线快速执行 - {route.name}"
        task = PatrolTask.objects.filter(route=route, name=task_name).first()
        if task is None:
            task = PatrolTask.objects.create(
                name=task_name,
                robot=route.robot,
                route=route,
                route_name=route.name,
                scheduled_start=now,
                scheduled_end=now + timezone.timedelta(hours=1),
                enabled=True,
                record_rosbag=record_rosbag,
                description="路径规划页面直接执行路线自动创建",
                created_by=request.user if request.user.is_authenticated else None,
            )
        else:
            task.robot = route.robot
            task.route_name = route.name
            task.scheduled_start = now
            task.scheduled_end = now + timezone.timedelta(hours=1)
            task.enabled = True
            task.record_rosbag = record_rosbag
            task.save(update_fields=["robot", "route_name", "scheduled_start", "scheduled_end", "enabled", "record_rosbag", "updated_at"])

        readiness_error = validate_task_execution_readiness(task)
        if readiness_error is not None:
            return readiness_error

        try:
            execution, created = _create_and_dispatch_execution(
                task,
                request.user if request.user.is_authenticated else None,
                loop_session_id=loop_session_id,
                round_number=round_number,
                command_options={
                    "record_rosbag": record_rosbag,
                    "loop_execution": loop_execution,
                    "loop_total": loop_total,
                },
                trace_id=_request_trace_id(request),
                execution_source="route_planner",
            )
        except TaskStateError as exc:
            return Response({"detail": str(exc)}, status=status.HTTP_409_CONFLICT)
        except OperationalError as exc:
            if "database is locked" not in str(exc).lower():
                raise
            return Response(
                {"detail": "数据库写入繁忙，本轮尚未创建，请稍后重试", "code": "DATABASE_BUSY"},
                status=status.HTTP_503_SERVICE_UNAVAILABLE,
            )
        execution.refresh_from_db()
        return _task_execution_response(execution, created)


class ZoneListView(APIView):
    """禁区列表视图"""
    permission_classes = [permissions.AllowAny]

    def get(self, request):
        zones = Zone.objects.all()
        serializer = ZoneSerializer(zones, many=True)
        return Response(serializer.data)

    def post(self, request):
        serializer = ZoneSerializer(data=request.data)
        serializer.is_valid(raise_exception=True)
        serializer.save()
        return Response(serializer.data, status=status.HTTP_201_CREATED)


class ZoneDetailView(APIView):
    """禁区详情视图"""
    permission_classes = [permissions.AllowAny]

    def get(self, request, pk):
        try:
            zone = Zone.objects.get(pk=pk)
            serializer = ZoneSerializer(zone)
            return Response(serializer.data)
        except Zone.DoesNotExist:
            return Response({"detail": "禁区不存在"}, status=status.HTTP_404_NOT_FOUND)

    def put(self, request, pk):
        try:
            zone = Zone.objects.get(pk=pk)
            serializer = ZoneSerializer(zone, data=request.data, partial=True)
            serializer.is_valid(raise_exception=True)
            serializer.save()
            return Response(serializer.data)
        except Zone.DoesNotExist:
            return Response({"detail": "禁区不存在"}, status=status.HTTP_404_NOT_FOUND)

    def delete(self, request, pk):
        try:
            zone = Zone.objects.get(pk=pk)
            zone.delete()
            return Response(status=status.HTTP_204_NO_CONTENT)
        except Zone.DoesNotExist:
            return Response({"detail": "禁区不存在"}, status=status.HTTP_404_NOT_FOUND)


class MapNavigationBoundaryView(APIView):
    permission_classes = [permissions.IsAuthenticated]

    def get(self, request, map_id):
        map_data = get_object_or_404(MapData, pk=map_id)
        boundary, _ = MapNavigationBoundary.objects.get_or_create(map_data=map_data)
        return Response(boundary_payload(boundary))

    @transaction.atomic
    def put(self, request, map_id):
        map_data = get_object_or_404(MapData, pk=map_id)
        boundary, _ = MapNavigationBoundary.objects.select_for_update().get_or_create(map_data=map_data)
        expected_revision = request.data.get("revision")
        if expected_revision is not None:
            try:
                expected_revision = int(expected_revision)
            except (TypeError, ValueError):
                return Response({"detail": "边界版本必须是整数"}, status=status.HTTP_400_BAD_REQUEST)
            if expected_revision != boundary.revision:
                return Response(
                    {"detail": "边界已被其他用户修改，请刷新后重试", "current_revision": boundary.revision},
                    status=status.HTTP_409_CONFLICT,
                )
        normalized = normalize_boundary_payload(request.data)
        boundary.outer_polygon = normalized["outer_polygon"]
        boundary.safety_margin_m = normalized["safety_margin_m"]
        boundary.revision += 1
        boundary.apply_status = "draft"
        boundary.apply_error = ""
        boundary.save()

        retained_ids = []
        for item in normalized["zones"]:
            zone = None
            if item.get("id"):
                zone = Zone.objects.filter(pk=item["id"], map_data=map_data).first()
            if zone is None:
                zone = Zone(map_data=map_data)
            for field in (
                "name", "zone_type", "polygon", "description", "active",
                "speed_limit_mps", "warning_distance_m",
            ):
                setattr(zone, field, item[field])
            zone.save()
            retained_ids.append(zone.id)
        map_data.zones.exclude(id__in=retained_ids).delete()
        robot = map_data.robot or Robot.objects.filter(routes__map_data=map_data).distinct().first()
        if robot:
            emit_center_log(
                robot=robot, level="INFO", module="boundary", event_code="boundary.draft_saved",
                message=f"导航边界草稿已保存，版本 {boundary.revision}",
                data={"revision": boundary.revision, "zone_count": len(retained_ids), "safety_margin_m": boundary.safety_margin_m},
                map_data=map_data,
            )
        return Response(boundary_payload(boundary))


class MapNavigationBoundaryPublishView(APIView):
    permission_classes = [permissions.IsAuthenticated]

    @transaction.atomic
    def post(self, request, map_id):
        map_data = get_object_or_404(MapData.objects.select_for_update(), pk=map_id)
        boundary = get_object_or_404(MapNavigationBoundary.objects.select_for_update(), map_data=map_data)
        if not boundary.outer_polygon or boundary.revision <= 0:
            return Response({"detail": "请先保存可行驶外边界"}, status=status.HTTP_409_CONFLICT)
        robot_id = request.data.get("robot_id")
        robot = (
            Robot.objects.filter(pk=robot_id).first() if robot_id
            else map_data.robot or Robot.objects.filter(routes__map_data=map_data).distinct().first()
        )
        if robot is None:
            return Response({"detail": "地图未关联机器人，无法发布边界"}, status=status.HTTP_409_CONFLICT)
        if str(robot.current_map_id or "") and str(robot.current_map_id) != str(map_data.id):
            return Response(
                {"detail": "只能向机器人当前活动地图发布边界，请先切换并确认地图"},
                status=status.HTTP_409_CONFLICT,
            )
        if not map_data.resolution or not map_data.width or not map_data.height or len(map_data.origin or []) < 2:
            return Response(
                {"detail": "地图缺少分辨率、尺寸或原点，无法生成 Nav2 边界掩膜"},
                status=status.HTTP_409_CONFLICT,
            )
        if TaskExecution.objects.filter(robot=robot, state__in=TaskExecution.ACTIVE_STATES).exists():
            return Response({"detail": "机器人正在执行任务，只能保存草稿，停止任务后才能发布"}, status=status.HTTP_409_CONFLICT)
        payload = boundary_payload(boundary)
        command = CommandService.create_robot_command(
            robot=robot,
            command_type="map.boundary_apply",
            payload={
                "reason": "route_planner_boundary_publish",
                "map_id": str(map_data.id),
                "map_version": robot.current_map_version or str(map_data.id),
                "boundary": payload,
            },
            operator=request.user if request.user.is_authenticated else None,
            expiry_seconds=180,
        )
        boundary.apply_status = "applying"
        boundary.apply_error = ""
        boundary.apply_command = command
        boundary.save(update_fields=["apply_status", "apply_error", "apply_command", "updated_at"])
        emit_center_log(
            robot=robot, level="INFO", module="boundary", event_code="boundary.publish_requested",
            message=f"正在发布导航边界版本 {boundary.revision}",
            data={"revision": boundary.revision, "zone_count": len(payload["zones"])},
            command=command, map_data=map_data,
        )
        response = boundary_payload(boundary)
        response["command_id"] = str(command.id)
        return Response(response, status=status.HTTP_202_ACCEPTED)

class TrackListView(APIView):
    """轨迹记录列表视图"""
    def get(self, request):
        tracks = Track.objects.select_related("robot", "map_data", "route", "task").all()
        serializer_class = TrackSummarySerializer if request.query_params.get("view") == "summary" else TrackSerializer
        serializer = serializer_class(tracks, many=True)
        return Response(serializer.data)

    def post(self, request):
        serializer = TrackSerializer(data=request.data)
        serializer.is_valid(raise_exception=True)
        serializer.save()
        return Response(serializer.data, status=status.HTTP_201_CREATED)


class TrackDetailView(APIView):
    """轨迹记录详情视图"""
    def get(self, request, pk):
        try:
            track = Track.objects.get(pk=pk)
            serializer = TrackSerializer(track)
            return Response(serializer.data)
        except Track.DoesNotExist:
            return Response({"detail": "轨迹不存在"}, status=status.HTTP_404_NOT_FOUND)

    def delete(self, request, pk):
        try:
            track = Track.objects.get(pk=pk)
            track.delete()
            return Response(status=status.HTTP_204_NO_CONTENT)
        except Track.DoesNotExist:
            return Response({"detail": "轨迹不存在"}, status=status.HTTP_404_NOT_FOUND)


class RobotConnectionView(APIView):
    """Deprecated P0 endpoint: devices must establish an outbound Edge connection."""

    def post(self, request):
        return Response(
            {"detail": "该接口已停用：机器狗必须通过 Edge Agent 主动连接中心平台"},
            status=status.HTTP_410_GONE,
        )


class RobotMapDownloadView(APIView):
    """Deprecated P0 endpoint: the center must not SSH into robots."""

    def post(self, request):
        return Response(
            {"detail": "该接口已停用：P0 不允许中心平台通过 SSH 主动访问机器狗"},
            status=status.HTTP_410_GONE,
        )


class CalendarDayListCreateView(APIView):
    def get(self, request):
        queryset = CalendarDay.objects.all()
        serializer = CalendarDaySerializer(queryset, many=True)
        return Response(serializer.data)

    def post(self, request):
        serializer = CalendarDaySerializer(data=request.data)
        serializer.is_valid(raise_exception=True)
        item = serializer.save()
        return Response(CalendarDaySerializer(item).data, status=status.HTTP_201_CREATED)


class CalendarDayDetailView(APIView):
    def get(self, request, pk):
        item = get_object_or_404(CalendarDay, pk=pk)
        return Response(CalendarDaySerializer(item).data)

    def put(self, request, pk):
        item = get_object_or_404(CalendarDay, pk=pk)
        serializer = CalendarDaySerializer(item, data=request.data, partial=True)
        serializer.is_valid(raise_exception=True)
        item = serializer.save()
        return Response(CalendarDaySerializer(item).data)

    def delete(self, request, pk):
        get_object_or_404(CalendarDay, pk=pk).delete()
        return Response(status=status.HTTP_204_NO_CONTENT)


class PatrolScheduleListCreateView(APIView):
    def get(self, request):
        queryset = PatrolSchedule.objects.select_related("robot", "task_template", "route", "map_data").all()
        robot = request.query_params.get("robot")
        schedule_type = request.query_params.get("schedule_type")
        enabled = request.query_params.get("enabled")
        if robot:
            queryset = queryset.filter(robot_id=robot)
        if schedule_type:
            queryset = queryset.filter(schedule_type=schedule_type)
        if enabled in {"true", "false"}:
            queryset = queryset.filter(enabled=(enabled == "true"))
        return Response(PatrolScheduleSerializer(queryset, many=True).data)

    def post(self, request):
        serializer = PatrolScheduleSerializer(data=request.data, context={"request": request})
        serializer.is_valid(raise_exception=True)
        schedule = serializer.save()
        return Response(PatrolScheduleSerializer(schedule).data, status=status.HTTP_201_CREATED)


class PatrolScheduleDetailView(APIView):
    def get(self, request, pk):
        schedule = get_object_or_404(PatrolSchedule, pk=pk)
        return Response(PatrolScheduleSerializer(schedule).data)

    def put(self, request, pk):
        schedule = get_object_or_404(PatrolSchedule, pk=pk)
        serializer = PatrolScheduleSerializer(schedule, data=request.data, partial=True, context={"request": request})
        serializer.is_valid(raise_exception=True)
        schedule = serializer.save()
        return Response(PatrolScheduleSerializer(schedule).data)

    def delete(self, request, pk):
        get_object_or_404(PatrolSchedule, pk=pk).delete()
        return Response(status=status.HTTP_204_NO_CONTENT)


class PatrolScheduleEnableView(APIView):
    enabled = True

    def post(self, request, pk):
        schedule = get_object_or_404(PatrolSchedule, pk=pk)
        schedule.enabled = self.enabled
        schedule.save(update_fields=["enabled", "updated_at"])
        return Response(PatrolScheduleSerializer(schedule).data)


class PatrolScheduleDisableView(PatrolScheduleEnableView):
    enabled = False


class PatrolScheduleRunNowView(APIView):
    def post(self, request, pk):
        schedule = get_object_or_404(
            PatrolSchedule.objects.select_related("robot", "task_template", "route", "map_data"),
            pk=pk,
        )
        run = ScheduleService.trigger_now(schedule, operator=request.user if request.user.is_authenticated else None)
        return Response(ScheduleRunSerializer(run).data, status=status.HTTP_202_ACCEPTED)


class PatrolCalendarView(APIView):
    def get(self, request):
        today = timezone.localdate()
        start = parse_date(request.query_params.get("from", "")) or today
        end = parse_date(request.query_params.get("to", "")) or (start + timedelta(days=6))
        if end < start:
            return Response({"detail": "to 必须晚于或等于 from"}, status=status.HTTP_400_BAD_REQUEST)
        if (end - start).days > 62:
            return Response({"detail": "单次最多查询 63 天"}, status=status.HTTP_400_BAD_REQUEST)
        robot = request.query_params.get("robot")
        payload = ScheduleService.calendar_payload(start, end, robot_id=int(robot) if robot else None)
        return Response(payload)


class ScheduleRunListView(APIView):
    def get(self, request):
        queryset = ScheduleRun.objects.select_related(
            "schedule", "schedule__task_template", "schedule__route", "robot", "task_execution"
        ).all()
        start = parse_date(request.query_params.get("from", ""))
        end = parse_date(request.query_params.get("to", ""))
        status_filter = request.query_params.get("status")
        robot = request.query_params.get("robot")
        if start:
            queryset = queryset.filter(planned_start_at__date__gte=start)
        if end:
            queryset = queryset.filter(planned_start_at__date__lte=end)
        if status_filter:
            queryset = queryset.filter(status=status_filter)
        if robot:
            queryset = queryset.filter(robot_id=robot)
        return Response(ScheduleRunSerializer(queryset[:200], many=True).data)


class PatrolTaskListCreateView(APIView):
    permission_classes = [permissions.AllowAny]

    def get(self, request):
        queryset = PatrolTask.objects.select_related("robot", "route", "route__map_data").all()
        return Response(PatrolTaskSerializer(queryset, many=True).data)

    def post(self, request):
        serializer = PatrolTaskCreateSerializer(data=request.data, context={"request": request})
        serializer.is_valid(raise_exception=True)
        task = serializer.save()
        return Response(PatrolTaskSerializer(task).data, status=status.HTTP_201_CREATED)


class PatrolTaskDetailView(APIView):
    permission_classes = [permissions.AllowAny]

    def get(self, request, task_id):
        task = get_object_or_404(
            PatrolTask.objects.select_related("robot", "route", "route__map_data"),
            pk=task_id,
        )
        return Response(PatrolTaskSerializer(task).data)

    def put(self, request, task_id):
        task = get_object_or_404(PatrolTask, pk=task_id)
        serializer = PatrolTaskCreateSerializer(
            task,
            data=request.data,
            partial=True,
            context={"request": request},
        )
        serializer.is_valid(raise_exception=True)
        route = serializer.validated_data.get("route", task.route)
        task = serializer.save(route_name=route.name if route else task.route_name)
        return Response(PatrolTaskSerializer(task).data)

    def delete(self, request, task_id):
        task = get_object_or_404(PatrolTask, pk=task_id)
        try:
            if request_force_delete(request):
                counts = _force_delete_patrol_task(task)
                return Response(
                    {"detail": "巡检任务及关联数据已强制删除。", "deleted": counts},
                    status=status.HTTP_200_OK,
                )
            task.delete()
            return Response(status=status.HTTP_204_NO_CONTENT)
        except ProtectedError as exc:
            return Response(
                {
                    "detail": str(exc.args[0])
                    if exc.args
                    else "该巡检任务已有执行记录或日历计划引用，不能直接删除。请先删除相关计划；历史执行记录保留用于追溯。",
                    "references": _task_force_delete_counts(task),
                },
                status=status.HTTP_409_CONFLICT,
            )


class PatrolTaskExecuteView(APIView):
    permission_classes = [permissions.AllowAny]

    def post(self, request, task_id):
        record_rosbag = request.data.get("record_rosbag")
        if record_rosbag is not None and not isinstance(record_rosbag, bool):
            return Response({"detail": "record_rosbag 必须是布尔值"}, status=status.HTTP_400_BAD_REQUEST)
        try:
            loop_execution, loop_session_id, round_number = parse_loop_execution_context(request.data)
        except ValueError as exc:
            return Response({"detail": str(exc)}, status=status.HTTP_400_BAD_REQUEST)
        task = get_object_or_404(
            PatrolTask.objects.select_related("robot", "route", "route__map_data"),
            pk=task_id,
        )
        existing = _existing_loop_execution(loop_session_id, round_number)
        if existing is not None:
            return _task_execution_response(existing, False)
        readiness_error = validate_task_execution_readiness(task)
        if readiness_error is not None:
            return readiness_error
        try:
            operator = request.user if request.user.is_authenticated else None
            execution, created = _create_and_dispatch_execution(
                task,
                operator,
                loop_session_id=loop_session_id,
                round_number=round_number,
                command_options={
                    "record_rosbag": record_rosbag,
                    "loop_execution": loop_execution,
                },
                trace_id=_request_trace_id(request),
                execution_source="guard_duty" if loop_execution else "task_center",
            )
        except TaskStateError as exc:
            return Response({"detail": str(exc)}, status=status.HTTP_409_CONFLICT)
        except OperationalError as exc:
            if "database is locked" not in str(exc).lower():
                raise
            return Response(
                {"detail": "数据库写入繁忙，本轮尚未创建，请稍后重试", "code": "DATABASE_BUSY"},
                status=status.HTTP_503_SERVICE_UNAVAILABLE,
            )
        execution.refresh_from_db()
        return _task_execution_response(execution, created)


class PatrolLoopSessionListCreateView(APIView):
    permission_classes = [permissions.AllowAny]

    def get(self, request):
        queryset = PatrolLoopSession.objects.select_related(
            "robot", "task", "current_execution"
        ).prefetch_related("events")
        robot_id = request.query_params.get("robot_id")
        if robot_id:
            queryset = queryset.filter(robot_id=robot_id)
        if request.query_params.get("active", "").lower() == "true":
            queryset = queryset.filter(state__in=PatrolLoopSession.ACTIVE_STATES)
        return Response(PatrolLoopSessionSerializer(queryset[:100], many=True).data)

    def post(self, request):
        serializer = PatrolLoopSessionCreateSerializer(data=request.data)
        serializer.is_valid(raise_exception=True)
        task = get_object_or_404(
            PatrolTask.objects.select_related("robot", "route", "route__map_data"),
            pk=serializer.validated_data["task_id"],
        )
        try:
            session, created = PatrolLoopService.create_session(
                task=task,
                duration_seconds=serializer.validated_data["duration_seconds"],
                rest_seconds=serializer.validated_data["rest_seconds"],
                session_id=serializer.validated_data.get("session_id"),
                operator=request.user if request.user.is_authenticated else None,
            )
            if created:
                session = PatrolLoopService.process(session.id)
        except (PatrolLoopError, TaskStateError) as exc:
            return Response({"detail": str(exc)}, status=status.HTTP_409_CONFLICT)
        return Response(
            PatrolLoopSessionSerializer(session).data,
            status=status.HTTP_201_CREATED if created else status.HTTP_200_OK,
        )


class PatrolLoopSessionDetailView(APIView):
    permission_classes = [permissions.AllowAny]

    def get(self, request, session_id):
        session = get_object_or_404(
            PatrolLoopSession.objects.select_related(
                "robot", "task", "current_execution"
            ).prefetch_related("events", "current_execution__events", "current_execution__commands__events"),
            pk=session_id,
        )
        return Response(PatrolLoopSessionSerializer(session).data)


class PatrolLoopSessionActionView(APIView):
    permission_classes = [permissions.AllowAny]
    action = ""

    def post(self, request, session_id):
        session = get_object_or_404(PatrolLoopSession, pk=session_id)
        operator = request.user if request.user.is_authenticated else None
        try:
            if self.action == "pause":
                session = PatrolLoopService.pause(session, operator)
            elif self.action in {"resume", "continue"}:
                session = PatrolLoopService.continue_recovery(session)
            else:
                session = PatrolLoopService.stop(session, operator)
        except (PatrolLoopError, TaskStateError) as exc:
            return Response({"detail": str(exc)}, status=status.HTTP_409_CONFLICT)
        return Response(PatrolLoopSessionSerializer(session).data, status=status.HTTP_202_ACCEPTED)


class PatrolLoopSessionPauseView(PatrolLoopSessionActionView):
    action = "pause"


class PatrolLoopSessionResumeView(PatrolLoopSessionActionView):
    action = "resume"


class PatrolLoopSessionContinueView(PatrolLoopSessionActionView):
    action = "continue"


class PatrolLoopSessionStopView(PatrolLoopSessionActionView):
    action = "stop"


class TaskExecutionListView(APIView):
    permission_classes = [permissions.AllowAny]

    def get(self, request):
        queryset = TaskExecution.objects.select_related(
            "task", "robot", "route", "map_data"
        ).prefetch_related("schedule_runs")
        filters = {
            "robot_id": request.query_params.get("robot_id") or request.query_params.get("robot"),
            "route_id": request.query_params.get("route_id") or request.query_params.get("route"),
            "map_data_id": request.query_params.get("map_id") or request.query_params.get("map"),
        }
        for field, value in filters.items():
            if not value:
                continue
            try:
                queryset = queryset.filter(**{field: int(value)})
            except (TypeError, ValueError):
                return Response(
                    {"detail": f"{field.removesuffix('_id')} 参数无效"},
                    status=status.HTTP_400_BAD_REQUEST,
                )
        state_filter = str(request.query_params.get("state") or "").strip()
        if state_filter:
            queryset = queryset.filter(state=state_filter)
        try:
            limit = min(50, max(1, int(request.query_params.get("limit", 20))))
        except (TypeError, ValueError):
            return Response({"detail": "limit 参数无效"}, status=status.HTTP_400_BAD_REQUEST)
        return Response(TaskExecutionSummarySerializer(queryset[:limit], many=True).data)


class TaskExecutionDetailView(APIView):
    permission_classes = [permissions.AllowAny]

    def get(self, request, execution_id):
        execution = get_object_or_404(
            TaskExecution.objects.select_related("task", "robot", "route", "map_data").prefetch_related(
                "events", "commands__events", "schedule_runs", "loop_events"
            ),
            pk=execution_id,
        )
        data = TaskExecutionSerializer(execution).data
        # The task state stream intentionally stays compact.  Structured logs
        # hold the detailed arrival/localization/avoidance stages needed for a
        # historical debug replay.  Return the newest bounded window here only;
        # other serializer call sites must not accidentally expand every task.
        logs = list(execution.system_logs.order_by("-occurred_at", "-id")[:200])
        data["system_logs"] = SystemLogSerializer(logs, many=True).data
        data["loop_events"] = PatrolLoopEventSerializer(execution.loop_events.all()[:100], many=True).data
        return Response(data)


class TaskExecutionCommandView(APIView):
    permission_classes = [permissions.AllowAny]
    command_type = ""

    def post(self, request, execution_id):
        serializer = TaskExecutionActionSerializer(data=request.data)
        serializer.is_valid(raise_exception=True)
        execution = get_object_or_404(TaskExecution, pk=execution_id)
        try:
            operator = request.user if request.user.is_authenticated else None
            command = CommandService.create(execution, self.command_type, operator)
        except TaskStateError as exc:
            return Response({"detail": str(exc)}, status=status.HTTP_409_CONFLICT)
        execution.refresh_from_db()
        data = TaskExecutionSerializer(execution).data
        data["created_command_id"] = str(command.id)
        return Response(data, status=status.HTTP_202_ACCEPTED)


class TaskExecutionPauseView(TaskExecutionCommandView):
    command_type = "task.pause"


class TaskExecutionResumeView(TaskExecutionCommandView):
    command_type = "task.resume"


class TaskExecutionResumeForwardView(TaskExecutionCommandView):
    command_type = "task.resume_forward"


class TaskExecutionCancelView(TaskExecutionCommandView):
    command_type = "task.cancel"


class TaskExecutionForceExitView(TaskExecutionCommandView):
    command_type = "task.force_exit"


class TaskExecutionTrajectoryView(APIView):
    permission_classes = [permissions.AllowAny]

    def get(self, request, execution_id):
        execution = get_object_or_404(TaskExecution, pk=execution_id)
        points = TrajectoryPoint.objects.filter(task_execution=execution).order_by("seq")
        return Response(
            {
                "task_execution_id": str(execution.id),
                "count": points.count(),
                "points": TrajectoryPointSerializer(points, many=True).data,
            }
        )


def _localization_command_payload(command):
    if not command:
        return None
    return {
        "id": str(command.id),
        "command_type": command.command_type,
        "status": command.status,
        "issued_at": command.issued_at,
        "started_at": command.started_at,
        "acknowledged_at": command.acknowledged_at,
        "finished_at": command.finished_at,
        "error_code": command.error_code,
        "error_message": command.error_message,
    }


class RobotStatusView(APIView):
    def get(self, request, robot_id):
        robot = get_object_or_404(Robot, pk=robot_id)
        latest = RobotStatusLatest.objects.filter(robot=robot).first()
        localization_command = robot.remote_commands.filter(
            command_type__in=["nav.initial_pose", "nav.relocalize"]
        ).order_by("-issued_at").first()
        return Response(
            {
                "robot_id": robot.id,
                "robot_code": robot.code,
                "connection_status": robot.effective_connection_status(),
                "raw_connection_status": robot.connection_status,
                "last_seen_at": robot.last_seen_at,
                "status": RobotStatusSerializer(latest).data if latest else None,
                "localization_command": _localization_command_payload(localization_command),
            }
        )


class RobotSessionListView(APIView):
    def get(self, request, robot_id):
        robot = get_object_or_404(Robot, pk=robot_id)
        sessions = RobotSession.objects.filter(robot=robot).order_by("-connected_at")[:100]
        return Response(RobotSessionSerializer(sessions, many=True).data)


class AlertTimelineView(APIView):
    def get(self, request, event_id):
        event = get_object_or_404(InspectionEvent, event_id=event_id)
        payload = AlertService.build_timeline(event)
        return Response(AlertTimelineSerializer(payload).data)


# ---------------------------------------------------------------------------
# Pending-map rosbag list & lightweight operator status registry
# ---------------------------------------------------------------------------
_ROSBAG_REGISTRY_PATH = Path("/opt/roamerx/shared/rosbag_registry.json")
_ROSBAG_ALLOWED_STATUS = {"pending", "processing", "mapped", "archived"}


def _load_rosbag_registry() -> dict:
    try:
        if _ROSBAG_REGISTRY_PATH.exists():
            data = json.loads(_ROSBAG_REGISTRY_PATH.read_text(encoding="utf-8"))
            return data if isinstance(data, dict) else {}
    except Exception:
        pass
    return {}


def _save_rosbag_registry(data: dict) -> None:
    _ROSBAG_REGISTRY_PATH.parent.mkdir(parents=True, exist_ok=True)
    tmp = _ROSBAG_REGISTRY_PATH.with_suffix(".tmp")
    tmp.write_text(json.dumps(data, ensure_ascii=False, indent=2), encoding="utf-8")
    tmp.replace(_ROSBAG_REGISTRY_PATH)


def _collect_robot_rosbags(robot: Robot) -> dict:
    import math as _math
    from datetime import datetime as _dt, timezone as _tz

    registry = _load_rosbag_registry()
    cmds = list(
        robot.remote_commands.filter(
            command_type__in=(
                "mapping.rosbag_start",
                "mapping.rosbag_stop",
                "mapping.start",
                "mapping.slam_start",
                "mapping.begin",
                "mapping.save",
            )
        ).order_by("issued_at")
    )

    sessions: dict[str, dict] = {}
    for c in cmds:
        rb = (c.result_payload or {}).get("rosbag") if isinstance(c.result_payload, dict) else None
        if not isinstance(rb, dict):
            continue
        bag_dir = str(rb.get("bag_dir") or "").strip()
        if not bag_dir:
            continue
        rec = sessions.setdefault(
            bag_dir,
            {
                "bag_dir": bag_dir,
                "bag_name": bag_dir.rstrip("/").rsplit("/", 1)[-1],
                "robot_id": robot.id,
                "robot_name": robot.name,
                "label": "",
                "mode": "在线建图",
                "started_at": None,
                "started_at_unix": 0,
                "finished_at": None,
                "duration_seconds": 0,
                "size_bytes": 0,
                "running": False,
                "sensor_coverage_complete": None,
                "missing_required_topics": [],
                "missing_sensor_groups": [],
                "zero_message_topics": [],
                "recording_stop_reason": None,
                "_has_stop_duration": False,
            },
        )
        req = c.payload if isinstance(c.payload, dict) else {}
        if c.command_type == "mapping.rosbag_start":
            rec["mode"] = "纯录包"
            lbl = str(req.get("map_name") or req.get("label") or "").strip()
            if lbl:
                rec["label"] = lbl
        elif c.command_type in ("mapping.start", "mapping.slam_start", "mapping.begin") and not rec["label"]:
            lbl = str(req.get("map_name") or req.get("label") or "").strip()
            if lbl:
                rec["label"] = lbl

        ts_unix = int(rb.get("started_at_unix") or 0)
        if ts_unix > 0 and (rec["started_at_unix"] == 0 or ts_unix < rec["started_at_unix"]):
            rec["started_at_unix"] = ts_unix
            rec["started_at"] = _dt.fromtimestamp(ts_unix, tz=_tz.utc).isoformat()
        elif not rec["started_at"] and c.issued_at:
            rec["started_at"] = c.issued_at.isoformat()

        sz = int(rb.get("size_bytes") or 0)
        if sz > rec["size_bytes"]:
            rec["size_bytes"] = sz

        dur = int(rb.get("duration_seconds") or 0)
        if c.command_type == "mapping.rosbag_stop" and dur > 0:
            rec["duration_seconds"] = dur
            rec["_has_stop_duration"] = True
            rec["finished_at"] = c.issued_at.isoformat() if c.issued_at else None
        elif not rec["_has_stop_duration"] and 0 < dur < 86400 and dur > rec["duration_seconds"]:
            rec["duration_seconds"] = dur
            if c.command_type == "mapping.save" and c.issued_at:
                rec["finished_at"] = c.issued_at.isoformat()

        integ = rb.get("recording_integrity")
        if isinstance(integ, dict):
            rec["sensor_coverage_complete"] = bool(integ.get("sensor_coverage_complete"))
            rec["missing_required_topics"] = list(integ.get("missing_required_topics") or [])
            rec["missing_sensor_groups"] = list(integ.get("missing_sensor_groups") or [])
            rec["zero_message_topics"] = list(integ.get("zero_message_topics") or [])
        if rb.get("recording_stop_reason"):
            rec["recording_stop_reason"] = rb.get("recording_stop_reason")

    # Overlay live rosbag status from RobotStatusLatest
    latest_status = RobotStatusLatest.objects.filter(robot=robot).first()
    live_rb = ((latest_status.raw_payload or {}).get("mapping") or {}).get("rosbag") if (latest_status and isinstance(latest_status.raw_payload, dict)) else None
    if isinstance(live_rb, dict) and live_rb.get("bag_dir"):
        bag_dir = str(live_rb["bag_dir"]).strip()
        rec = sessions.setdefault(
            bag_dir,
            {
                "bag_dir": bag_dir,
                "bag_name": bag_dir.rstrip("/").rsplit("/", 1)[-1],
                "robot_id": robot.id,
                "robot_name": robot.name,
                "label": "",
                "mode": "纯录包",
                "started_at": None,
                "started_at_unix": 0,
                "finished_at": None,
                "duration_seconds": 0,
                "size_bytes": 0,
                "running": False,
                "sensor_coverage_complete": None,
                "missing_required_topics": [],
                "missing_sensor_groups": [],
                "zero_message_topics": [],
                "recording_stop_reason": None,
                "_has_stop_duration": False,
            },
        )
        if int(live_rb.get("size_bytes") or 0) > rec["size_bytes"]:
            rec["size_bytes"] = int(live_rb["size_bytes"])
        if int(live_rb.get("started_at_unix") or 0) > 0 and rec["started_at_unix"] == 0:
            rec["started_at_unix"] = int(live_rb["started_at_unix"])
            rec["started_at"] = _dt.fromtimestamp(rec["started_at_unix"], tz=_tz.utc).isoformat()
        if bool(live_rb.get("running")) and robot.effective_connection_status() == "online":
            rec["running"] = True
            rec["duration_seconds"] = max(rec["duration_seconds"], int(live_rb.get("duration_seconds") or 0))

    items = []
    for bag_dir, rec in sessions.items():
        rec.pop("_has_stop_duration", None)
        meta = registry.get(bag_dir) or {}
        if meta.get("label"):
            rec["label"] = str(meta["label"])
        if not rec["label"]:
            rec["label"] = rec["bag_name"]
        rec["note"] = str(meta.get("note") or "")
        rec["updated_at"] = meta.get("updated_at")
        sz = int(rec["size_bytes"] or 0)
        rec["volume_count_est"] = int(_math.ceil(sz / (2 * 1024 ** 3))) if sz > 0 else 0
        rec["zero_message_count"] = len(rec.get("zero_message_topics") or [])
        _dur = max(0, int(rec.get("duration_seconds") or 0))
        if meta.get("distance_m") is not None:
            rec["estimated_distance_m"] = float(meta["distance_m"])
            rec["distance_source"] = "measured"
        else:
            # 含转弯/停顿的综合巡检均速估算（0.75 m/s）；出图后可覆盖为实测里程
            rec["estimated_distance_m"] = int(round(_dur * 0.75)) if _dur > 0 else 0
            rec["distance_source"] = "estimated"
        if rec["running"]:
            rec["status"] = "recording"
        elif meta.get("status") in _ROSBAG_ALLOWED_STATUS:
            rec["status"] = meta["status"]
        elif sz <= 0:
            rec["status"] = "archived"
        else:
            rec["status"] = "pending"
        items.append(rec)

    items.sort(key=lambda x: (x.get("started_at") or "", x.get("bag_name") or ""), reverse=True)
    summary = {
        "total": len(items),
        "recording": sum(1 for x in items if x["status"] == "recording"),
        "pending": sum(1 for x in items if x["status"] == "pending"),
        "processing": sum(1 for x in items if x["status"] == "processing"),
        "mapped": sum(1 for x in items if x["status"] == "mapped"),
        "archived": sum(1 for x in items if x["status"] == "archived"),
        "total_size_bytes": sum(int(x["size_bytes"] or 0) for x in items if x["status"] != "archived"),
        "total_duration_seconds": sum(int(x["duration_seconds"] or 0) for x in items if x["status"] != "archived"),
        "total_estimated_distance_m": sum(float(x.get("estimated_distance_m") or 0) for x in items if x["status"] != "archived"),
    }
    return {
        "robot": {
            "id": robot.id,
            "name": robot.name,
            "connection_status": robot.effective_connection_status(),
            "last_seen": latest_status.sampled_at.isoformat() if latest_status else None,
        },
        "summary": summary,
        "items": items,
    }


class RobotMappingRosbagListView(APIView):
    """返回机器狗待制图 rosbag 列表及概要统计（离线可用，数据来自云端指令历史与实时状态）。"""
    permission_classes = [permissions.AllowAny]

    def get(self, request, robot_id=None):
        if robot_id is not None:
            robot = get_object_or_404(Robot, pk=robot_id)
        else:
            rid = request.query_params.get("robot_id")
            robot = get_object_or_404(Robot, pk=rid) if rid else Robot.objects.order_by("id").first()
            if not robot:
                return Response({"robot": None, "summary": {}, "items": []})
        return Response(_collect_robot_rosbags(robot))


class RobotMappingRosbagMetaView(APIView):
    """更新某个 rosbag 的人工制图状态、展示名称与备注。"""
    permission_classes = [permissions.AllowAny]

    def post(self, request, robot_id=None):
        from datetime import datetime as _dt, timezone as _tz
        bag_dir = str(request.data.get("bag_dir") or "").strip()
        if not bag_dir or not bag_dir.startswith("/"):
            return Response({"detail": "invalid bag_dir"}, status=400)
        reg = _load_rosbag_registry()
        entry = dict(reg.get(bag_dir) or {})
        if "status" in request.data:
            st = str(request.data.get("status") or "").strip()
            if st not in _ROSBAG_ALLOWED_STATUS:
                return Response({"detail": f"status must be one of {sorted(_ROSBAG_ALLOWED_STATUS)}"}, status=400)
            entry["status"] = st
        if "label" in request.data:
            entry["label"] = str(request.data.get("label") or "").strip()[:120]
        if "note" in request.data:
            entry["note"] = str(request.data.get("note") or "").strip()[:400]
        entry["updated_at"] = _dt.now(tz=_tz.utc).isoformat()
        reg[bag_dir] = entry
        _save_rosbag_registry(reg)
        return Response({"ok": True, "bag_dir": bag_dir, "meta": entry})
