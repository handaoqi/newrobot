from __future__ import annotations

from decimal import Decimal
import uuid

from django.conf import settings
from django.db import transaction
from django.utils import timezone
from rest_framework.exceptions import ValidationError

from ..models import InspectionEvent, MediaAsset, Robot, TaskExecution, TrajectoryPoint
from .event_location_service import freeze_location, telemetry_event_location


def vehicle_parking_class(detection: dict) -> str:
    """An explicit nonvehicle class always wins over legacy event titles."""
    aliases = {
        **dict.fromkeys(("bicycle", "bike", "自行车"), "bicycle"),
        **dict.fromkeys(("car", "automobile", "vehicle", "汽车", "机动车"), "car"),
        **dict.fromkeys(("motorcycle", "motorbike", "ebike", "e-bike", "scooter", "电动车", "电瓶车", "电动自行车", "摩托车"), "motorcycle"),
        **dict.fromkeys(("truck", "lorry", "卡车", "货车"), "truck"),
    }
    for field in ("object_class", "class"):
        value = str(detection.get(field) or "").strip().lower()
        if value:
            return aliases.get(value, "")
    values = {str(detection.get(field) or "").strip().lower() for field in ("type", "event_type", "label")}
    for value in values:
        if value in aliases:
            return aliases[value]
    if values & {"机动车违停"}:
        return "car"
    if values & {"电动自行车/摩托车违停"}:
        return "motorcycle"
    if values & {"bicycle", "bike", "自行车", "vehicle_illegal_parking", "自行车违停", "车辆违停"}:
        return "bicycle"
    if any("自行车" in value or "bicycle" in value for value in values):
        return "bicycle"
    return ""


def vehicle_parking_label(detection: dict) -> str:
    """Return distinct human-readable title per vehicle class."""
    cls = vehicle_parking_class(detection)
    if detection.get("alert_instance_id"):
        return {"bicycle": "自行车检测告警", "motorcycle": "摩托车检测告警", "car": "汽车检测告警",
                "truck": "卡车检测告警"}.get(cls, "车辆检测告警")
    if cls == "truck":
        return "卡车违停"
    if cls == "car":
        return "机动车违停"
    if cls == "motorcycle":
        return "电动自行车/摩托车违停"
    return "自行车违停"


def vehicle_parking_speech_text(detection: dict, fallback_text: str) -> str:
    """Return distinct broadcast speech text per vehicle class using one consistent template."""
    cls = vehicle_parking_class(detection)
    if cls == "truck":
        return "您好，这里禁止卡车长时间停放，请尽快驶离指定区域，感谢配合。"
    if cls == "car":
        return "您好，这里禁止机动车长时间停放，请尽快驶离指定区域，感谢配合。"
    if cls == "motorcycle":
        return "您好，这里禁止电动自行车和摩托车长时间停放，请尽快驶离指定区域，感谢配合。"
    return fallback_text or "您好，这里禁止自行车长时间停放，请尽快驶离指定区域，感谢配合。"


def is_bicycle_detection(detection: dict) -> bool:
    """Keep the business event center scoped to vehicle illegal parking alerts."""
    if any(str(detection.get(field) or "").strip() for field in ("object_class", "class")):
        return bool(vehicle_parking_class(detection))
    values = {
        str(detection.get(field) or "").strip().lower()
        for field in ("object_class", "class", "type", "event_type", "label")
    }
    if values & {
        "bicycle",
        "car",
        "motorcycle",
        "truck",
        "bike",
        "自行车",
        "vehicle_illegal_parking",
        "自行车违停",
        "机动车违停",
        "电动自行车/摩托车违停",
        "车辆违停",
    }:
        return True
    return any("自行车" in value or "bicycle" in value for value in values)


def is_bicycle_alert(payload: dict) -> bool:
    detection = dict(payload.get("detection") or {})
    detection.setdefault("event_type", payload.get("event_type"))
    return is_bicycle_detection(detection)


def is_low_battery_alert(payload: dict) -> bool:
    event_type = str(payload.get("event_type") or "").strip().lower()
    source_code = str((payload.get("source") or {}).get("code") or "").strip().upper()
    object_class = str((payload.get("detection") or {}).get("class") or "").strip().lower()
    return (
        event_type in {"low_battery_alert", "low_battery_return_charge"}
        or source_code in {"LOW_BATTERY_ALERT", "LOW_BATTERY_RETURN_CHARGE"}
        or object_class == "low_battery"
    )


def should_register_edge_alert(payload: dict) -> bool:
    """Register business bicycle events and the operator-facing battery safety alert."""
    return is_bicycle_alert(payload) or is_low_battery_alert(payload)


def _decimal(value):
    return Decimal(str(value)) if value is not None else None


def _confidence_percent(value) -> float:
    confidence = float(value or 0)
    return round(confidence * 100 if confidence <= 1 else confidence, 2)


def _bicycle_alert_cooldown_seconds() -> int:
    try:
        return max(0, int(settings.BICYCLE_ALERT_COOLDOWN_SECONDS))
    except (AttributeError, TypeError, ValueError):
        return 10


class AlertService:
    @staticmethod
    @transaction.atomic
    def ingest_obstacle_stage(
        robot: Robot,
        execution: TaskExecution,
        payload: dict,
        *,
        occurred_at,
    ) -> tuple[InspectionEvent, bool]:
        """Create one durable alert per physical-obstacle episode and append stages."""
        episode_id = str(payload.get("obstacle_episode_id") or "").strip()
        if not episode_id:
            raise ValueError("obstacle_episode_id is required")
        event_id = uuid.uuid5(
            uuid.NAMESPACE_URL,
            f"roamerx:obstacle:{execution.pk}:{episode_id}",
        )
        locked_robot = Robot.objects.select_for_update().get(pk=robot.pk)
        event = InspectionEvent.objects.select_for_update().filter(event_id=event_id).first()
        created = event is None
        stage = str(payload.get("stage") or "DETECTED_STOP")
        attempt = int(payload.get("recovery_attempt") or 0)
        max_attempts = int(payload.get("max_recovery_attempts") or 3)
        fallback_description = {
            "DETECTED_STOP": "发现障碍物，已停车",
            "WAITING_PROGRESS": "障碍物前等待局部绕行",
            "RECOVERY_ATTEMPT": f"正在进行第 {attempt}/{max_attempts} 次后退绕行避障",
            "DISSUASION": "三次避障失败，请离开巡检线路",
            "SAFE_OBSERVING": "障碍安全观察中",
            "CLEAR_CONFIRMED": "障碍已连续清除",
            "RESUMED": "障碍清除，任务已恢复",
        }.get(stage, "巡检线路障碍")
        description = str(payload.get("alert_description") or fallback_description)
        stage_record = {
            "stage": stage,
            "attempt": attempt,
            "description": description,
            "reported_at": payload.get("reported_at"),
            "collision_zone": payload.get("collision_zone"),
            "collision_points_inside": payload.get("collision_points_inside"),
            "front_obstacle_distance_m": payload.get("front_obstacle_distance_m"),
            "rear_clearance_m": payload.get("rear_clearance_m"),
            "left_clearance_m": payload.get("left_clearance_m"),
            "right_clearance_m": payload.get("right_clearance_m"),
            "action_result": payload.get("action_result") or {},
        }
        risk = "high" if stage in {"DISSUASION", "SAFE_OBSERVING"} else (
            "medium" if stage == "RECOVERY_ATTEMPT" else "low"
        )
        user_stage_rank = {"DETECTED_STOP": 1, "RECOVERY_ATTEMPT": 2, "DISSUASION": 3}
        stage_rank = user_stage_rank.get(stage, 0)
        title = description
        pending_snapshot = MediaAsset.objects.filter(
            robot=locked_robot,
            event_id=event_id,
            media_type="snapshot",
        ).order_by("created_at").first()
        if created:
            pose = dict(payload.get("pose") or {})
            event = InspectionEvent.objects.create(
                event_id=event_id,
                robot=locked_robot,
                task_execution=execution,
                map_data=execution.map_data,
                title=title,
                event_type="navigation_obstacle",
                location=locked_robot.location,
                detected_at=occurred_at,
                confidence=100,
                risk_level=risk,
                description=title,
                raw_detection={
                    "obstacle_episode_id": episode_id,
                    "stages": [stage_record],
                    "current_stage": stage,
                    "highest_user_stage": stage if stage_rank else "",
                    "highest_user_stage_rank": stage_rank,
                    "navigation_context": freeze_location(payload.get("navigation_context"), occurred_at),
                },
                map_id=str(getattr(execution.map_data, "map_id", "") or ""),
                map_version=str(getattr(execution.map_data, "version", "") or ""),
                frame_id=str(pose.get("frame_id") or "map"),
                position_x=_decimal(pose.get("x")),
                position_y=_decimal(pose.get("y")),
                position_yaw=_decimal(pose.get("yaw")),
                source_component="edge-agent",
                source_code="COLLISION_STOP",
                snapshot_asset=pending_snapshot,
                snapshot_url=pending_snapshot.url if pending_snapshot else "",
            )
            locked_robot.today_alerts += 1
            locked_robot.save(update_fields=["today_alerts", "updated_at"])
            return event, True
        raw = dict(event.raw_detection or {})
        stages = list(raw.get("stages") or [])
        existing_index = next(
            (
                index
                for index, item in enumerate(stages)
                if isinstance(item, dict)
                and item.get("stage") == stage
                and int(item.get("attempt") or 0) == attempt
            ),
            None,
        )
        if existing_index is None:
            stages.append(stage_record)
        else:
            stages[existing_index] = {**stages[existing_index], **stage_record}
        highest_rank = int(raw.get("highest_user_stage_rank") or 0)
        raw.update({"obstacle_episode_id": episode_id, "stages": stages, "current_stage": stage})
        if stage_rank >= highest_rank and stage_rank > 0:
            raw["highest_user_stage"] = stage
            raw["highest_user_stage_rank"] = stage_rank
            event.title = title
            event.description = description
        risk_rank = {"low": 0, "medium": 1, "high": 2}
        retained_risk = max(
            (event.risk_level, risk), key=lambda value: risk_rank.get(value, 0)
        )
        event.risk_level = retained_risk
        event.raw_detection = raw
        update_fields = ["title", "description", "risk_level", "raw_detection", "updated_at"]
        if event.snapshot_asset_id is None and pending_snapshot is not None:
            event.snapshot_asset = pending_snapshot
            event.snapshot_url = pending_snapshot.url
            update_fields.extend(["snapshot_asset", "snapshot_url"])
        event.save(update_fields=update_fields)
        return event, False

    @staticmethod
    def _recent_bicycle_event(robot: Robot) -> InspectionEvent | None:
        """Find the still-cooling bicycle incident for this robot.

        The check uses the server-created timestamp rather than device event
        time: a delayed/retried device payload must not bypass the cooldown by
        carrying an old or future timestamp.
        """
        cooldown_seconds = _bicycle_alert_cooldown_seconds()
        if cooldown_seconds <= 0:
            return None
        cutoff = timezone.now() - timezone.timedelta(seconds=cooldown_seconds)
        candidates = InspectionEvent.objects.filter(
            robot=robot,
            created_at__gte=cutoff,
        ).order_by("-created_at")[:20]
        for event in candidates:
            detection = dict(event.raw_detection or {})
            detection.update(
                {
                    "label": detection.get("label") or event.title,
                    "type": detection.get("type") or event.event_type,
                    "object_class": detection.get("object_class") or event.object_class,
                }
            )
            if is_bicycle_detection(detection):
                return event
        return None

    @staticmethod
    def _merge_bicycle_event(event: InspectionEvent, detection: dict) -> InspectionEvent:
        """Keep one operator-facing record while retaining merge diagnostics."""
        raw_detection = dict(event.raw_detection or {})
        initial_location = raw_detection.get("navigation_context", {})
        aggregation = dict(raw_detection.get("alert_aggregation") or {})
        aggregation["merged_reports"] = max(1, int(aggregation.get("merged_reports") or 1)) + 1
        aggregation["cooldown_seconds"] = _bicycle_alert_cooldown_seconds()
        aggregation["last_merged_at"] = timezone.now().isoformat()
        raw_detection.update(detection)
        raw_detection["navigation_context"] = initial_location
        raw_detection["alert_aggregation"] = aggregation

        bbox = detection.get("bbox") or {}
        updates = {
            "raw_detection": raw_detection,
            "confidence": max(event.confidence, Decimal(str(_confidence_percent(detection.get("confidence"))))),
            "snapshot_url": detection.get("snapshot_url") or event.snapshot_url,
            "camera_id": detection.get("camera_id") or event.camera_id,
            "stream_id": detection.get("stream_id") or event.stream_id,
            "object_class": detection.get("object_class") or event.object_class,
            "track_id": detection.get("track_id") or event.track_id,
            "bbox_x": bbox.get("x") if bbox.get("x") is not None else event.bbox_x,
            "bbox_y": bbox.get("y") if bbox.get("y") is not None else event.bbox_y,
            "bbox_width": bbox.get("width") if bbox.get("width") is not None else event.bbox_width,
            "bbox_height": bbox.get("height") if bbox.get("height") is not None else event.bbox_height,
        }
        for field, value in updates.items():
            setattr(event, field, value)
        event.save(update_fields=[*updates, "updated_at"])
        return event

    @staticmethod
    @transaction.atomic
    def ingest_telemetry_bicycle_detection(
        robot: Robot,
        detection: dict,
        *,
        location: str,
        reported_at,
        camera_id: str,
        stream_id: str,
        frame_width,
        frame_height,
    ) -> tuple[InspectionEvent, bool]:
        """Create one confirmed bicycle incident or merge a cooling duplicate."""
        locked_robot = Robot.objects.select_for_update().get(pk=robot.pk)
        instance = detection.get("alert_instance_id")
        event_uuid = None
        if instance:
            try:
                event_uuid = uuid.uuid5(uuid.NAMESPACE_URL, f"roamerx:vehicle:{robot.pk}:{uuid.UUID(str(instance))}")
            except (ValueError, TypeError, AttributeError):
                raise ValidationError({"alert_instance_id": "Invalid vehicle alert UUID"})
            existing = InspectionEvent.objects.filter(event_id=event_uuid, robot=locked_robot).first()
            if existing:
                return existing, False
        existing = None if instance else AlertService._recent_bicycle_event(locked_robot)
        if existing:
            return AlertService._merge_bicycle_event(existing, detection), False

        bbox = detection.get("bbox") or {}
        _resolved_label = (
            vehicle_parking_label(detection)
            if is_bicycle_detection(detection)
            else (detection.get("label") or detection.get("type") or "AI识别事件")
        )
        event = InspectionEvent.objects.create(
            event_id=event_uuid or uuid.uuid4(),
            robot=locked_robot,
            title=_resolved_label,
            event_type=detection.get("type", "generic_detection"),
            location=location,
            detected_at=detection.get("event_time") or reported_at,
            confidence=_confidence_percent(detection.get("confidence")),
            risk_level=detection.get("risk_level", "medium"),
            status="pending",
            snapshot_url=detection.get("snapshot_url", ""),
            description=f"板端识别上报: {_resolved_label}",
            camera_id=detection.get("camera_id") or camera_id,
            stream_id=detection.get("stream_id") or stream_id,
            object_class=detection.get("object_class", ""),
            track_id=detection.get("track_id", ""),
            bbox_x=bbox.get("x"),
            bbox_y=bbox.get("y"),
            bbox_width=bbox.get("width"),
            bbox_height=bbox.get("height"),
            frame_width=frame_width,
            frame_height=frame_height,
            raw_detection={
                **detection,
                "navigation_context": (
                    freeze_location(detection.get("navigation_context"), detection.get("event_time") or reported_at)
                    if "navigation_context" in detection
                    else telemetry_event_location(robot, detection.get("event_time") or reported_at)
                ),
                "alert_aggregation": {
                    "confirmed_frames": detection.get("confirmed_frames", 3),
                    "confirmation_window_seconds": detection.get("confirmation_window_seconds"),
                    "reminder_sequence": detection.get("reminder_sequence"),
                    "merged_reports": 1,
                    "cooldown_seconds": 300 if instance else _bicycle_alert_cooldown_seconds(),
                    "created_at": timezone.now().isoformat(),
                },
            },
            source_component="bike_bot",
            source_code="BICYCLE_ALERT",
        )
        locked_robot.today_alerts += 1
        locked_robot.save(update_fields=["today_alerts", "updated_at"])
        return event, True

    @staticmethod
    @transaction.atomic
    def ingest_edge_alert(robot: Robot, payload: dict) -> tuple[InspectionEvent | None, bool]:
        if not should_register_edge_alert(payload):
            return None, False
        existing = InspectionEvent.objects.filter(event_id=payload["event_id"]).first()
        if existing:
            return existing, False

        locked_robot = Robot.objects.select_for_update().get(pk=robot.pk)
        detection = payload.get("detection") or {}
        if is_bicycle_alert(payload) and not detection.get("alert_instance_id"):
            cooling_event = AlertService._recent_bicycle_event(locked_robot)
            if cooling_event:
                return AlertService._merge_bicycle_event(cooling_event, detection), False

        execution = None
        if payload.get("task_execution_id"):
            execution = TaskExecution.objects.filter(pk=payload["task_execution_id"], robot=locked_robot).first()
        media = payload.get("media") or {}
        snapshot = None
        clip = None
        if media.get("snapshot_media_id"):
            snapshot = MediaAsset.objects.filter(media_id=media["snapshot_media_id"], robot=locked_robot).first()
        if snapshot is None:
            snapshot = MediaAsset.objects.filter(
                robot=locked_robot, event_id=payload["event_id"], media_type="snapshot",
            ).order_by("created_at").first()
        if media.get("clip_media_id"):
            clip = MediaAsset.objects.filter(media_id=media["clip_media_id"], robot=locked_robot).first()
        pose = payload.get("pose") or {}
        source = payload.get("source") or {}
        bbox = detection.get("bbox") or {}
        event = InspectionEvent.objects.create(
            event_id=payload["event_id"],
            robot=locked_robot,
            task_execution=execution,
            map_data=execution.map_data if execution else None,
            title=detection.get("label") or payload["event_type"],
            event_type=payload["event_type"],
            location=locked_robot.location,
            detected_at=payload["occurred_at"],
            confidence=_confidence_percent(detection.get("confidence")),
            risk_level=payload.get("severity", "medium"),
            snapshot_url=snapshot.url if snapshot else "",
            snapshot_asset=snapshot,
            clip_asset=clip,
            map_id=payload.get("map_id", ""),
            map_version=payload.get("map_version", ""),
            frame_id=pose.get("frame_id", "map"),
            position_x=_decimal(pose.get("x")),
            position_y=_decimal(pose.get("y")),
            position_yaw=_decimal(pose.get("yaw")),
            source_component=source.get("component", ""),
            source_code=source.get("code", ""),
            model_version=source.get("model_version", ""),
            object_class=detection.get("class", ""),
            track_id=detection.get("track_id", ""),
            bbox_x=bbox.get("x"),
            bbox_y=bbox.get("y"),
            bbox_width=bbox.get("width"),
            bbox_height=bbox.get("height"),
            frame_width=detection.get("frame_width"),
            frame_height=detection.get("frame_height"),
            raw_detection={
                **detection,
                "attributes": payload.get("attributes") or {},
                "navigation_context": freeze_location(payload.get("navigation_context"), payload["occurred_at"]),
            },
            description=f"Edge Agent 上报: {payload['event_type']}",
        )
        locked_robot.today_alerts += 1
        locked_robot.save(update_fields=["today_alerts", "updated_at"])
        return event, True

    @staticmethod
    def build_timeline(event: InspectionEvent) -> dict:
        trajectory = []
        if event.task_execution_id:
            start = event.detected_at - timezone.timedelta(seconds=30)
            end = event.detected_at + timezone.timedelta(seconds=30)
            trajectory = list(
                TrajectoryPoint.objects.filter(
                    task_execution=event.task_execution,
                    sampled_at__gte=start,
                    sampled_at__lte=end,
                ).values("seq", "sampled_at", "x", "y", "yaw", "localization_status")
            )
        task_events = []
        if event.task_execution_id:
            task_events = list(
                event.task_execution.events.filter(
                    occurred_at__lte=event.detected_at + timezone.timedelta(seconds=30)
                )
                .order_by("-occurred_at")[:20]
                .values("state", "state_version", "event_type", "occurred_at", "reason_code")
            )
        return {
            "event_id": str(event.event_id),
            "task_execution_id": str(event.task_execution_id) if event.task_execution_id else None,
            "pose": {
                "frame_id": event.frame_id,
                "x": event.position_x,
                "y": event.position_y,
                "yaw": event.position_yaw,
            },
            "trajectory": trajectory,
            "task_events": list(reversed(task_events)),
            "media": {
                "snapshot_media_id": str(event.snapshot_asset.media_id) if event.snapshot_asset else None,
                "clip_media_id": str(event.clip_asset.media_id) if event.clip_asset else None,
            },
        }
